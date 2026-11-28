package com.crrc.phm.download;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.*;
import java.nio.file.*;
import java.nio.file.attribute.UserPrincipal;
import java.util.*;
import java.util.zip.*;

/**
 * Stages program-only updates and retains rollback copies of service state.
 * @author Jin GuoYang
 * @since 2026/11/28
 */
final class AgentUpgrade {
    private static final ObjectMapper JSON = new ObjectMapper();
    private final Path root, directory, staged, backup;
    private final List<String> programs = new ArrayList<>();
    private final List<String> installed = new ArrayList<>();
    private final List<String> replaced = new ArrayList<>();
    private final Map<Path,Path> states = new LinkedHashMap<>();
    private final Map<Path,UserPrincipal> owners = new HashMap<>();
    final String version;

    AgentUpgrade(Path root, Path archive) throws Exception {
        this.root=root.toRealPath();
        if (!this.root.equals(root)) throw new IOException("部署目录不是规范真实路径");
        List<String> names=new ArrayList<>();String jar=null;
        try (ZipFile zip=new ZipFile(archive.toFile())) {
            Set<String> unique=new HashSet<>();
            Enumeration<? extends ZipEntry> entries=zip.entries();
            while(entries.hasMoreElements()) {
                ZipEntry entry=entries.nextElement();String name=entry.getName();
                if (name.startsWith("/") || name.contains("\\") || Arrays.asList(name.split("/")).contains(".."))
                    throw new IOException("升级包路径无效");
                if (!unique.add(name)) throw new IOException("升级包包含重复路径");
                if (entry.isDirectory()) continue;
                if (name.matches("rail-data-agent-[0-9]+\\.[0-9]+\\.[0-9]+\\.jar")) {
                    if(jar!=null)throw new IOException("升级包必须仅包含一个 Agent 主 JAR");jar=name;
                }
                if (program(name)) names.add(name);
                else if (!Arrays.asList("README.md","config.example.properties","raw-data-download.service").contains(name))
                    throw new IOException("升级包包含非程序文件："+name);
            }
            if(jar==null || !names.contains("start.sh")) throw new IOException("升级包缺少 Agent JAR 或启动脚本");
            version=jar.substring("rail-data-agent-".length(),jar.length()-4);
            directory=Files.createTempDirectory(root,".rail-upgrade-");
            staged=Files.createDirectory(directory.resolve("staged"));
            backup=Files.createDirectory(directory.resolve("backup"));
            long total=0;
            for(String name:names) {
                Path target=checked(name);Path file=staged.resolve(name);
                Files.createDirectories(file.getParent());
                try(InputStream input=zip.getInputStream(zip.getEntry(name));OutputStream output=Files.newOutputStream(file)) {
                    byte[] block=new byte[65536];int size;
                    while((size=input.read(block))!=-1){
                        total+=size;if(total>512L*1024*1024)throw new IOException("升级包解压大小超过上限");
                        output.write(block,0,size);
                    }
                }
                programs.add(name);
            }
            String script=new String(Files.readAllBytes(staged.resolve("start.sh")),java.nio.charset.StandardCharsets.UTF_8);
            if(!script.contains(jar))throw new IOException("启动脚本与升级 JAR 版本不一致");
        }
    }
    private static boolean program(String name) {
        return name.equals("start.sh") || name.matches("rail-data-agent-[0-9]+\\.[0-9]+\\.[0-9]+\\.jar")
                || name.matches("lib/[A-Za-z0-9_.-]+\\.jar");
    }
    private Path checked(String name) throws IOException {
        if(!program(name))throw new IOException("升级目标不是程序文件");
        Path path=root.resolve(name);
        for(Path cursor=path;!cursor.equals(root);cursor=cursor.getParent())
            if(Files.isSymbolicLink(cursor))throw new IOException("升级目标包含符号链接："+path);
        if(Files.exists(path) && !Files.isRegularFile(path))throw new IOException("升级目标不是普通文件："+path);
        return path;
    }
    Path directory(){return directory;}
    void snapshot(Path path) throws Exception {
        if(states.containsKey(path))return;
        if(Files.isSymbolicLink(path))throw new IOException("状态文件不能是符号链接："+path);
        Path cursor=path.getParent();
        while(!Files.exists(cursor))cursor=cursor.getParent();
        if(!cursor.toRealPath().equals(cursor))throw new IOException("状态文件目录包含符号链接："+path);
        Path saved=null;
        if(Files.exists(path)){
            if(!Files.isRegularFile(path))throw new IOException("状态备份不是普通文件："+path);
            saved=directory.resolve("state-"+states.size());
            Files.copy(path,saved,StandardCopyOption.COPY_ATTRIBUTES);
            owners.put(path,Files.getOwner(path));
        }
        states.put(path,saved);
    }
    void apply() throws Exception {
        snapshot(root.resolve(".rail-java-install.json"));
        for(String name:programs) {
            Path target=checked(name);
            if(Files.exists(target)) {
                Path previous=backup.resolve(name);Files.createDirectories(previous.getParent());
                Files.move(target,previous,StandardCopyOption.ATOMIC_MOVE);replaced.add(name);
            }
            Files.createDirectories(target.getParent());
            Files.move(staged.resolve(name),target,StandardCopyOption.ATOMIC_MOVE);installed.add(name);
        }
        LinkedHashSet<String> manifest=new LinkedHashSet<>();
        Path file=root.resolve(".rail-java-install.json");
        if(Files.exists(file))manifest.addAll(JSON.readValue(file.toFile(),List.class));
        for(String name:programs)manifest.add(root.resolve(name).toString());
        JSON.writeValue(file.toFile(),manifest);
    }
    void rollback() throws Exception {
        List<String> backwards=new ArrayList<>(installed);Collections.reverse(backwards);
        for(String name:backwards)Files.deleteIfExists(checked(name));
        backwards=new ArrayList<>(replaced);Collections.reverse(backwards);
        for(String name:backwards)Files.move(backup.resolve(name),checked(name),StandardCopyOption.ATOMIC_MOVE);
        for(Map.Entry<Path,Path> entry:states.entrySet()) {
            Path target=entry.getKey(),saved=entry.getValue();
            if(saved==null)Files.deleteIfExists(target);
            else {
                Files.copy(saved,target,StandardCopyOption.REPLACE_EXISTING,StandardCopyOption.COPY_ATTRIBUTES);
                UserPrincipal owner=owners.get(target);
                if(owner!=null && !owner.equals(Files.getOwner(target)))Files.setOwner(target,owner);
            }
        }
    }
}
