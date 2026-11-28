package com.crrc.phm.download;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.*;
import java.net.*;
import java.nio.channels.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.sql.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.zip.*;

/**
 * Java 8 compatible SSH deployment and service management entry point.
 * @author Jin GuoYang
 * @since 2026/11/27
 */
public final class AgentManager {
    private static final ObjectMapper JSON = new ObjectMapper();
    private final Map<String,Object> request;
    private final Path root;
    private final String unit = "raw-data-download.service";
    private final Path unitFile = Paths.get(System.getProperty("rail.manager.units","/etc/systemd/system"),unit);
    private final Path journal = Paths.get(System.getProperty("rail.manager.journal","/var/lib/rail-data-lifecycle"),"java-uninstall.json");

    private AgentManager(Map<String,Object> request) throws Exception {
        this.request=request;
        root=Paths.get(text(request,"directory"));
        if (!root.toString().matches("/[A-Za-z0-9_./-]+")) throw new IOException("部署目录含无效字符");
        validate(root);
    }
    private static void stage(String message) {
        System.err.println("RAIL_STAGE:"+message);
        System.err.flush();
    }
    private static String text(Map<?,?> map,String key) { return String.valueOf(map.get(key)); }
    private static void validate(Path path) throws IOException {
        if (!path.isAbsolute() || path.getNameCount()<2 || !path.normalize().equals(path))
            throw new IOException("请输入至少两级的真实绝对目录");
        Path cursor=path;
        while (!Files.exists(cursor,LinkOption.NOFOLLOW_LINKS)) cursor=cursor.getParent();
        if (!cursor.toRealPath().equals(cursor)) throw new IOException("目录包含符号链接");
    }
    private static String command(String... args) throws Exception {
        String description=String.join(" ",args);
        stage("正在执行系统命令 "+description);
        Path log=null;
        try {
            log=Files.createTempFile("rail-command-", ".log");
            Process process=new ProcessBuilder(args).redirectErrorStream(true).redirectOutput(log.toFile()).start();
            if (!process.waitFor(70,TimeUnit.SECONDS)) { process.destroyForcibly(); throw new IOException("系统命令超时"); }
            String output=new String(Files.readAllBytes(log),StandardCharsets.UTF_8).trim();
            if (process.exitValue()!=0) throw new IOException("退出码 "+process.exitValue()+"："+output);
            return output;
        } catch (IOException error) {
            throw new IOException("执行失败："+description+"；临时目录："+System.getProperty("java.io.tmpdir")+"；"+error.getMessage(),error);
        } finally { if (log!=null) Files.deleteIfExists(log); }
    }

    private String property(String key) throws Exception {
        try {
            String output=command("systemctl","show","-p",key,unit);
            return systemProperty(output,key);
        }
        catch (IOException error) {
            if ("WorkingDirectory".equals(key) && !Files.exists(unitFile)) return "";
            throw error;
        }
    }
    static String systemProperty(String output,String key) {
        String prefix=key+"=";
        for (String line:output.split("\\r?\\n")) {
            if (line.startsWith(prefix)) return line.substring(prefix.length());
        }
        return "";
    }
    static String javaEnvironment(String home) throws IOException {
        if (home.indexOf('\n')>=0 || home.indexOf('\r')>=0 || home.indexOf('\0')>=0)
            throw new IOException("Java 路径含无效字符");
        String escaped=home.replace("\\","\\\\").replace("\"","\\\"").replace("%","%%");
        return "[Service]\nEnvironment=\"JAVA_HOME="+escaped+"\"\n";
    }

    private void configureJava() throws Exception {
        stage("正在为 systemd 服务配置已验证的 Java 环境");
        Object supplied=request.get("java");
        if (supplied==null) throw new IOException("未提供已验证的 Java 路径");
        Path executable=Paths.get(supplied.toString()).toRealPath();
        if (!Files.isExecutable(executable) || !executable.getFileName().toString().equals("java")
                || !executable.getParent().getFileName().toString().equals("bin"))
            throw new IOException("Java 可执行文件路径无效");
        Path directory=unitFile.resolveSibling(unit+".d");
        if (Files.isSymbolicLink(directory)) throw new IOException("服务扩展目录不能是符号链接");
        Files.createDirectories(directory);
        Path file=directory.resolve("20-rail-java.conf");
        if (Files.isSymbolicLink(file)) throw new IOException("Java 服务配置不能是符号链接");
        Path temporary=Files.createTempFile(directory,".rail-java-",".tmp");
        try {
            Files.write(temporary,javaEnvironment(executable.getParent().getParent().toString()).getBytes(StandardCharsets.UTF_8));
            Files.move(temporary,file,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(temporary); }
        command("systemctl","daemon-reload");
    }

    private IOException startupFailure(String reason, Exception original) {
        StringBuilder details=new StringBuilder(reason);
        if (original!=null) details.append("\n").append(original.getMessage());
        try {
            details.append("\n\n服务状态\n").append(command("systemctl","show",
                    "-p","ActiveState","-p","SubState","-p","Result","-p","ExecMainCode",
                    "-p","ExecMainStatus","-p","User",unit));
        } catch (Exception error) { details.append("\n读取服务状态失败：").append(error.getMessage()); }
        try {
            details.append("\n\n最近服务日志\n").append(command("journalctl","--no-pager","--all","-o","cat","-u",unit,"-n","35"));
        } catch (Exception error) { details.append("\n读取服务日志失败：").append(error.getMessage()); }
        return new IOException(details.toString(),original);
    }

    private Map<String,Object> waitForReady() throws Exception {
        stage("正在等待 Agent 服务和 HTTP 接口就绪（最多 30 秒）");
        long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(30);
        while (System.nanoTime()<deadline) {
            Map<String,Object> current=state();
            if (Boolean.TRUE.equals(current.get("process"))) {
                try {
                    HttpURLConnection connection=(HttpURLConnection)new URL(
                            "http://127.0.0.1:"+current.get("port")+"/api/config").openConnection(Proxy.NO_PROXY);
                    connection.setConnectTimeout(1000);connection.setReadTimeout(1000);
                    try (InputStream input=connection.getInputStream()) {
                        Map<?,?> configuration=JSON.readValue(input,Map.class);
                        Object pid=configuration.get("pid");
                        if (pid==null ? configuration.get("lines") instanceof List :
                                String.valueOf(current.get("pid")).equals(String.valueOf(pid))) {
                            stage("Agent 服务及 HTTP 接口已就绪");
                            return current;
                        }
                    } finally { connection.disconnect(); }
                } catch (IOException ignored) { }
            }
            if ("failed".equals(property("ActiveState"))) break;
            Thread.sleep(500);
        }
        throw startupFailure("Agent 启动失败或 30 秒内未就绪。请查看以下状态与日志。",null);
    }

    private Map<String,Object> startService() throws Exception {
        bound();
        normalizeShellScript(root.resolve("start.sh"));
        configureJava();
        command("systemctl","reset-failed",unit);
        try { command("systemctl","start",unit); }
        catch (Exception failure) { throw startupFailure("systemctl 启动命令失败。",failure); }
        return waitForReady();
    }

    static void normalizeShellScript(Path file) throws IOException {
        if (!Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS)) throw new IOException("启动脚本缺失或不是普通文件："+file);
        byte[] original=Files.readAllBytes(file);
        byte[] normalized=new String(original,StandardCharsets.UTF_8).replace("\r\n","\n").replace("\r","\n").getBytes(StandardCharsets.UTF_8);
        if (!Arrays.equals(original,normalized)) Files.write(file,normalized);
    }
    static void writePort(Path file, int port) throws IOException {
        if (port<1 || port>65535) throw new IOException("通讯端口须为 1～65535");
        Properties values=new Properties();
        try (Reader reader=Files.newBufferedReader(file,StandardCharsets.UTF_8)) { values.load(reader); }
        values.setProperty("http.port",String.valueOf(port));
        Path temporary=Files.createTempFile(file.getParent(),".rail-port-",".tmp");
        try {
            Files.copy(file,temporary,StandardCopyOption.REPLACE_EXISTING,StandardCopyOption.COPY_ATTRIBUTES);
            try (Writer writer=Files.newBufferedWriter(temporary,StandardCharsets.UTF_8)) { values.store(writer,null); }
            Files.setOwner(temporary,Files.getOwner(file));
            Files.move(temporary,file,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(temporary); }
    }

    private Properties config() throws Exception {
        Properties values=new Properties();
        try (Reader reader=Files.newBufferedReader(root.resolve("config.properties"),StandardCharsets.UTF_8)) { values.load(reader); }
        Path db=root.resolve("config.properties.sqlite");
        if (Files.isRegularFile(db)) {
            try (Connection conn=DriverManager.getConnection("jdbc:sqlite:file:"+db+"?mode=ro");
                 Statement statement=conn.createStatement();
                 ResultSet rows=statement.executeQuery("select properties from site_config where id=1")) {
                if (rows.next()) values.load(new StringReader(rows.getString(1)));
            }
        }
        return values;
    }
    private Map<String,Object> runtime() throws Exception {
        Path file=root.resolve(".rail-agent-runtime.json");
        return Files.isRegularFile(file) ? JSON.readValue(file.toFile(),Map.class) : new HashMap<>();
    }
    private Map<String,Object> state() throws Exception {
        stage("正在识别 Agent 部署和服务状态");
        boolean installed=Files.isRegularFile(root.resolve("config.properties")) && Files.isRegularFile(root.resolve("start.sh"));
        boolean jar=false;
        if (Files.isDirectory(root)) try (DirectoryStream<Path> files=Files.newDirectoryStream(root,"*.jar")) {
            for (Path file:files) if (file.getFileName().toString().matches("(rail-data-agent|raw-data-download)-.*\\.jar")) jar=true;
        }
        installed &= jar;
        String working=property("WorkingDirectory");
        boolean registered=working.equals(root.toString());
        String problem=!working.isEmpty() && !registered ? "systemd 服务属于其他部署目录" : null;
        if (!installed && Files.isDirectory(root)) try (DirectoryStream<Path> files=Files.newDirectoryStream(root)) {
            if (files.iterator().hasNext()) problem="指定目录非空且不是完整 Agent";
        }
        Map<String,Object> result=new LinkedHashMap<>();
        result.put("installed",installed); result.put("registered",registered); result.put("process",false);
        result.put("pid",0); result.put("directory",root.toString()); result.put("problem",problem);
        result.put("port",null); result.put("settings",new HashMap<>());
        String machine=new String(Files.readAllBytes(Paths.get("/etc/machine-id")),StandardCharsets.UTF_8).trim();
        result.put("instance",Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest((machine+"\0"+root).getBytes(StandardCharsets.UTF_8))));
        if (installed && problem==null) {
            Properties values=config();
            String pid=registered ? property("MainPID") : "0";
            boolean running=registered && !"0".equals(pid) && "active".equals(property("ActiveState"));
            Map<String,Object> live=runtime();
            if (!registered && live.get("pid")!=null) {
                String candidate=live.get("pid").toString();
                if (candidate.matches("[0-9]+")) {
                    Path process=Paths.get("/proc",candidate);
                    if (Files.exists(process.resolve("cwd")) && process.resolve("cwd").toRealPath().equals(root)) {
                        String cmd=new String(Files.readAllBytes(process.resolve("cmdline")),StandardCharsets.UTF_8);
                        if (cmd.contains("rail-data-agent-") && cmd.contains("-jar")) { pid=candidate;running=true; }
                    }
                }
            }
            Object port=running && pid.equals(String.valueOf(live.get("pid"))) ? live.get("port") : values.getProperty("http.port","8099");
            result.put("pid",pid); result.put("process",running); result.put("port",Integer.parseInt(String.valueOf(port)));
            result.put("settings",values);
        }
        return result;
    }
    private void bound() throws Exception {
        if (!root.toString().equals(property("WorkingDirectory"))) throw new IOException("systemd 部署目录不匹配");
    }
    private static void write(Path file,Object value) throws Exception {
        Files.createDirectories(file.getParent());
        Path temp=Files.createTempFile(file.getParent(),".rail-write-",".tmp");
        try {
            JSON.writeValue(temp.toFile(),value);
            try (FileChannel channel=FileChannel.open(temp,StandardOpenOption.WRITE)) { channel.force(true); }
            Files.move(temp,file,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(temp); }
    }
    private Object precheck() throws Exception {
        Map<?,?> input=(Map<?,?>)request.get("initial");
        stage("正在校验结果目录路径");
        Path path=Paths.get(text(input,"path")); validate(path);
        if (path.equals(root)||root.startsWith(path)) throw new IOException("结果目录不能包含部署目录");
        stage("正在检查目标目录及上级目录权限");
        Path anchor=path;
        while (!Files.exists(anchor)) anchor=anchor.getParent();
        if (!Files.isWritable(anchor)||!Files.isExecutable(anchor)) throw new IOException("目标目录不可写入");
        if (Files.isDirectory(path)) try (DirectoryStream<Path> files=Files.newDirectoryStream(path)) {
            if (files.iterator().hasNext()) throw new IOException("新站点结果目录必须为空");
        }
        stage("正在读取目标磁盘可用空间");
        long available=Files.getFileStore(anchor).getUsableSpace(),minimum=Long.parseLong(text(input,"minimumBytes"));
        Map<String,Object> result=new HashMap<>();
        result.put("targetUsableBytes",available);result.put("minimumBytes",minimum);
        result.put("ready",available>=minimum);result.put("migrationRequired",false);result.put("sourceBytes",0);
        result.put("remainingBytes",available);return result;
    }
    private void install() throws Exception {
        if (Files.exists(journal)) throw new IOException("有未完成卸载");
        if (Files.exists(root)) try (DirectoryStream<Path> files=Files.newDirectoryStream(root)) {
            if (files.iterator().hasNext()) throw new IOException("部署目录已存在");
        }
        if (!property("WorkingDirectory").isEmpty()) throw new IOException("服务已存在");
        Files.createDirectories(root);
        stage("正在解压 Agent 安装包");
        List<String> manifest=new ArrayList<>();
        try (ZipInputStream zip=new ZipInputStream(Files.newInputStream(Paths.get(text(request,"archive"))))) {
            ZipEntry entry;
            while ((entry=zip.getNextEntry())!=null) {
                Path file=root.resolve(entry.getName()).normalize();
                if (!file.startsWith(root)) throw new IOException("安装包路径越界");
                if (entry.isDirectory()) Files.createDirectories(file);
                else { Files.createDirectories(file.getParent()); Files.copy(zip,file); manifest.add(file.toString()); }
            }
        }
        normalizeShellScript(root.resolve("start.sh"));
        stage("正在写入站点配置");
        Properties values=new Properties();
        try (Reader reader=Files.newBufferedReader(root.resolve("config.example.properties"),StandardCharsets.UTF_8)) { values.load(reader); }
        Map<?,?> initial=(Map<?,?>)request.get("initial");
        for (Map.Entry<?,?> item:initial.entrySet()) values.setProperty(item.getKey().toString(),item.getValue().toString());
        values.setProperty("http.port",text(request,"port"));
        Path jobs=Paths.get(values.getProperty("jobs.directory")); validate(jobs);
        if (jobs.equals(root)||root.startsWith(jobs)) throw new IOException("结果目录无效");
        if (Files.isDirectory(jobs)) try (DirectoryStream<Path> files=Files.newDirectoryStream(jobs)) {
            if (files.iterator().hasNext()) throw new IOException("结果目录非空");
        }
        Files.createDirectories(jobs);
        try (Writer writer=Files.newBufferedWriter(root.resolve("config.properties"),StandardCharsets.UTF_8)) { values.store(writer,null); }
        String user=text(request,"user");
        if ("root".equals(user)) {
            try { command("id","phm-download"); } catch (IOException e) { command("useradd","--system","--no-create-home","--shell","/usr/sbin/nologin","phm-download"); }
            user="phm-download";
        }
        command("chown",user,root.toString(),jobs.toString());
        String token=UUID.randomUUID().toString().replace("-","")+UUID.randomUUID().toString().replace("-","");
        Files.write(root.resolve("agent.env"),("RAW_DOWNLOAD_ADMIN_TOKEN="+token+"\n").getBytes(StandardCharsets.UTF_8));
        command("chmod","600",root.resolve("agent.env").toString());
        String unitText="[Unit]\nDescription=Rail Data Agent\nAfter=network-online.target\n[Service]\nType=simple\nUser="+user+"\nWorkingDirectory="+root+"\nEnvironmentFile="+root.resolve("agent.env")+"\nExecStart=/bin/bash "+root.resolve("start.sh")+"\nRestart=on-failure\n[Install]\nWantedBy=multi-user.target\n";
        Files.write(unitFile,unitText.getBytes(StandardCharsets.UTF_8),StandardOpenOption.CREATE_NEW);
        manifest.add(root.resolve("config.properties").toString());manifest.add(root.resolve("agent.env").toString());
        write(root.resolve(".rail-java-install.json"),manifest);
        command("systemctl","daemon-reload");command("systemctl","enable",unit);
        startService();
    }
    private Map<String,Object> maintenance(String operation) throws Exception {
        Files.write(root.resolve(".rail-uninstall-maintenance"),operation.getBytes(StandardCharsets.US_ASCII));
        Map<String,Object> status=state();
        if (!Boolean.TRUE.equals(status.get("process"))) return new HashMap<>();
        URL url=new URL("http://127.0.0.1:"+status.get("port")+"/api/maintenance");
        HttpURLConnection connection=(HttpURLConnection)url.openConnection(Proxy.NO_PROXY);
        connection.setConnectTimeout(5000);connection.setReadTimeout(10000);connection.setRequestProperty("X-Rail-Maintenance",operation);
        try (InputStream input=connection.getInputStream()) {
            Map<String,Object> live=JSON.readValue(input,Map.class);
            if (!String.valueOf(status.get("pid")).equals(String.valueOf(live.get("pid")))) throw new IOException("实例身份变化");
            return live;
        } finally { connection.disconnect(); }
    }
    static String fileDigest(Path file) throws Exception {
        MessageDigest hash=MessageDigest.getInstance("SHA-256");
        try (InputStream input=Files.newInputStream(file)) {
            byte[] block=new byte[65536];int count;
            while ((count=input.read(block))!=-1) hash.update(block,0,count);
        }
        return Base64.getEncoder().encodeToString(hash.digest());
    }
    static void addRemovalFile(Map<String,String> entries,Path file,boolean mutable) throws Exception {
        if (!Files.exists(file,LinkOption.NOFOLLOW_LINKS)) return;
        validate(file);
        if (!Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS)) throw new IOException("删除范围包含特殊文件："+file);
        entries.put(file.toString(),mutable?"runtime":fileDigest(file));
    }
    static String jobsIdentity(Path jobs,String expected) throws Exception {
        validate(jobs);
        Path marker=jobs.resolve(".raw-download-directory-id");
        if (!Files.isRegularFile(marker,LinkOption.NOFOLLOW_LINKS)) return null;
        String identity=new String(Files.readAllBytes(marker),StandardCharsets.US_ASCII);
        if (!identity.matches("[0-9a-f-]{36}") || (expected!=null && !expected.equals(identity)))
            throw new IOException("结果目录归属标识不匹配，未执行删除："+jobs);
        return identity;
    }
    static void addJobsFiles(Map<String,String> entries,Path jobs) throws Exception {
        Files.walkFileTree(jobs,new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult visitFile(Path file,java.nio.file.attribute.BasicFileAttributes attrs) throws IOException {
                if (!attrs.isRegularFile()) throw new IOException("结果目录含符号链接或特殊文件："+file);
                try {
                    String name=file.getFileName().toString();
                    addRemovalFile(entries,file,name.startsWith("tasks.sqlite") || name.equals("task.json") || name.equals("task.json.tmp"));
                } catch (Exception failure) { throw new IOException(failure); }
                return FileVisitResult.CONTINUE;
            }
        });
    }
    static void removeEmptyDirectories(Path directory) throws IOException {
        if (!Files.isDirectory(directory,LinkOption.NOFOLLOW_LINKS)) return;
        Files.walkFileTree(directory,new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult postVisitDirectory(Path dir,IOException error) throws IOException {
                if (error!=null) throw error;
                try { Files.delete(dir); } catch (DirectoryNotEmptyException retained) { }
                return FileVisitResult.CONTINUE;
            }
        });
    }
    private void clearFailedState() throws Exception {
        try { command("systemctl","reset-failed",unit); }
        catch (IOException error) {
            String message=error.getMessage().toLowerCase(Locale.ROOT);
            if (!message.contains("not loaded") && !message.contains("not found")) throw error;
        }
    }

    private Map<String,Object> serviceConfiguration(Map<String,Object> info) throws Exception {
        HttpURLConnection connection=(HttpURLConnection)new URL("http://127.0.0.1:"+info.get("port")+"/api/config").openConnection(Proxy.NO_PROXY);
        connection.setConnectTimeout(3000);connection.setReadTimeout(5000);
        try(InputStream input=connection.getInputStream()) {
            Map<String,Object> config=JSON.readValue(input,Map.class);
            if(!String.valueOf(info.get("pid")).equals(String.valueOf(config.get("pid"))))throw new IOException("Agent 实例身份变化");
            return config;
        } finally {connection.disconnect();}
    }
    static int compareVersions(String first,String second) throws IOException {
        if(!first.matches("[0-9]+\\.[0-9]+\\.[0-9]+") || !second.matches("[0-9]+\\.[0-9]+\\.[0-9]+"))throw new IOException("Agent 版本无效");
        String[] a=first.split("\\."),b=second.split("\\.");
        for(int i=0;i<3;i++){int result=Integer.compare(Integer.parseInt(a[i]),Integer.parseInt(b[i]));if(result!=0)return result;}
        return 0;
    }
    private Object upgrade() throws Exception {
        if(Files.exists(journal))throw new IOException("请先完成 Agent 卸载维护");
        bound();Map<String,Object> info=state();
        if(!Boolean.TRUE.equals(info.get("process")))throw new IOException("Agent 未运行，请先启动服务");
        Map<?,?> initial=(Map<?,?>)request.get("initial");
        String target=text(initial,"version");
        Map<String,Object> config=serviceConfiguration(info);
        if(compareVersions(text(config,"version"),target)>=0)return Collections.singletonMap("deferred",false);
        Path archive=Paths.get(text(request,"archive"));
        if(!fileDigest(archive).equals(text(initial,"sha256")))throw new IOException("Agent 升级包校验失败");
        Path marker=root.resolve(".rail-uninstall-maintenance");
        if(Files.exists(marker,LinkOption.NOFOLLOW_LINKS))throw new IOException("Agent 已有维护操作，稍后自动更新");
        String operation=UUID.randomUUID().toString().replace("-","");
        AgentUpgrade update=null;boolean stopped=false;
        try {
            stage("正在确认 Agent 在途任务和下载");
            Map<String,Object> live=maintenance(operation);
            if(((Number)live.getOrDefault("busyTasks",0)).longValue()+((Number)live.getOrDefault("downloads",0)).longValue()>0)
                return Collections.singletonMap("deferred",true);
            update=new AgentUpgrade(root,archive);
            if(!target.equals(update.version))throw new IOException("升级包版本与请求不一致");
            stage("Agent 空闲，正在停止服务并备份配置和任务库");
            command("systemctl","stop",unit);stopped=true;
            for(String name:Arrays.asList("config.properties","config.properties.sqlite","config.properties.sqlite-wal","config.properties.sqlite-shm","agent.env",".rail-agent-runtime.json"))update.snapshot(root.resolve(name));
            Path jobs=Paths.get(String.valueOf(live.get("jobs")));validate(jobs);
            for(String name:Arrays.asList("tasks.sqlite","tasks.sqlite-wal","tasks.sqlite-shm",".raw-download-directory-id"))update.snapshot(jobs.resolve(name));
            update.snapshot(unitFile.resolveSibling(unit+".d").resolve("20-rail-java.conf"));
            stage("正在更新 Agent 程序；回退备份："+update.directory());
            update.apply();
            Map<String,Object> ready=startService();
            if(!target.equals(serviceConfiguration(ready).get("version")))throw new IOException("Agent 更新后版本核验失败");
            ready.put("deferred",false);ready.put("upgraded",true);ready.put("backup",update.directory().toString());
            return ready;
        } catch(Exception failure) {
            if(stopped && update!=null) {
                try {
                    command("systemctl","stop",unit);update.rollback();
                    command("systemctl","daemon-reload");command("systemctl","start",unit);waitForReady();
                } catch(Exception rollback){failure.addSuppressed(rollback);}
            }
            throw failure;
        } finally {
            if(Files.isRegularFile(marker,LinkOption.NOFOLLOW_LINKS) && operation.equals(new String(Files.readAllBytes(marker),StandardCharsets.US_ASCII)))Files.delete(marker);
        }
    }

    private Object execute() throws Exception {
        String action=text(request,"action");
        if (Files.exists(journal.resolveSibling("uninstall.json")) && !action.equals("check"))
            throw new IOException("检测到旧版未完成卸载，请先完成原卸载操作");

        if (action.equals("check")) return state();
        if (action.equals("credentials")) {
            bound();
            Properties environment=new Properties();
            try (Reader reader=Files.newBufferedReader(root.resolve("agent.env"),StandardCharsets.UTF_8)) {
                environment.load(reader);
            }
            String token=environment.getProperty("RAW_DOWNLOAD_ADMIN_TOKEN",environment.getProperty("RAW_DOWNLOAD_TOKEN"));
            if (token==null || token.trim().isEmpty()) throw new IOException("Agent 部署凭据不可用，请核对 agent.env");
            return Collections.singletonMap("token",token);
        }
        if (action.equals("precheck")) return precheck();
        Files.createDirectories(journal.getParent());
        try (FileChannel channel=FileChannel.open(journal.resolveSibling("java-manager.lock"),StandardOpenOption.CREATE,StandardOpenOption.WRITE);
             FileLock lock=channel.lock()) {
            if (action.equals("upgrade")) return upgrade();
            if (action.equals("install")) {
                install();Map<String,Object> info=state();
                info.put("admin_token",new String(Files.readAllBytes(root.resolve("agent.env")),StandardCharsets.UTF_8).trim().split("=",2)[1]);
                return info;
            }
            if (action.equals("start")) {
                if (Files.exists(journal)) throw new IOException("请先完成卸载");
                Map<String,Object> info=state();
                if (!Boolean.TRUE.equals(info.get("installed"))||info.get("problem")!=null) throw new IOException("部署不完整或服务目录不匹配");
                if (Boolean.TRUE.equals(info.get("process"))) return info;
                if (!Boolean.TRUE.equals(info.get("registered"))) {
                    String user=text(request,"user");
                    if ("root".equals(user)) user="phm-download";
                    command("id",user);
                    String definition="[Unit]\nDescription=Rail Data Agent\nAfter=network-online.target\n[Service]\nUser="+user+"\nWorkingDirectory="+root+"\nEnvironmentFile=-"+root.resolve("agent.env")+"\nExecStart=/bin/bash "+root.resolve("start.sh")+"\nRestart=on-failure\n[Install]\nWantedBy=multi-user.target\n";
                    Files.write(unitFile,definition.getBytes(StandardCharsets.UTF_8),StandardOpenOption.CREATE_NEW);
                    command("systemctl","daemon-reload");command("systemctl","enable",unit);
                }
                return startService();
            }
            if (action.equals("restart") || action.equals("configure-port")) {
                if (Files.exists(journal)) throw new IOException("有未完成卸载");
                bound();
                String restartId=UUID.randomUUID().toString().replace("-","");
                stage("正在检查未完成任务和结果下载");
                Map<String,Object> live;
                try { live=maintenance(restartId); }
                catch (Exception failure) {
                    Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                    throw failure;
                }
                long busy=((Number)live.getOrDefault("busyTasks",0)).longValue()+((Number)live.getOrDefault("downloads",0)).longValue();
                if (busy>0) {
                    Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                    return Collections.singletonMap("deferred",true);
                }
                if (action.equals("configure-port")) {
                    Path file=root.resolve("config.properties");
                    int previous=Integer.parseInt(config().getProperty("http.port","8099"));
                    int desired=Integer.parseInt(text(request,"port"));
                    boolean changed=false;
                    try {
                        if (desired<1 || desired>65535) throw new IOException("通讯端口须为 1～65535");
                        if (desired!=previous) {
                            try (ServerSocket probe=new ServerSocket()) {
                                probe.bind(new InetSocketAddress("127.0.0.1",desired));
                            }
                        }
                        stage("正在更新 Agent 通讯端口为 "+desired);
                        changed=true;
                        writePort(file,desired);
                        command("systemctl","stop",unit);
                        Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                        startService();
                        return Collections.singletonMap("deferred",false);
                    } catch (Exception failure) {
                        try {
                            if (changed) {
                                writePort(file,previous);
                                command("systemctl","stop",unit);
                                Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                                startService();
                            }
                        } catch (Exception rollback) { failure.addSuppressed(rollback); }
                        throw failure;
                    } finally { Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance")); }
                }
                Map<String,Object> last=live.containsKey("jobs")?live:runtime();
                Path source=last.containsKey("jobs")?Paths.get(last.get("jobs").toString()):null;
                Path destination;
                try {
                    destination=Paths.get(config().getProperty("jobs.directory"));
                    validate(destination);
                    if (source!=null && !source.equals(destination)) {
                        JobsDirectory.Check check=JobsDirectory.check(source,destination.toString(),
                                Long.parseLong(config().getProperty("limits.free.bytes","0")));
                        if (!check.ready) throw new IOException("目标空间不足，稍后重启");
                    }
                } catch (Exception failure) {
                    Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                    throw failure;
                }
                command("systemctl","stop",unit);
                if (source!=null && !source.equals(destination)) {
                    stage("正在迁移历史任务及结果目录");
                    final Path from=source;
                    final Path to=destination.resolveSibling(destination.getFileName()+".rail-migration-"+restartId);
                    if (Files.exists(to)) throw new IOException("迁移暂存目录已存在");

                    Files.walkFileTree(from,new SimpleFileVisitor<Path>() {
                        @Override public FileVisitResult preVisitDirectory(Path dir,java.nio.file.attribute.BasicFileAttributes attrs) throws IOException {
                            Files.createDirectories(to.resolve(from.relativize(dir)));return FileVisitResult.CONTINUE;
                        }
                        @Override public FileVisitResult visitFile(Path file,java.nio.file.attribute.BasicFileAttributes attrs) throws IOException {
                            if (!attrs.isRegularFile()) throw new IOException("迁移源含特殊文件");
                            Files.copy(file,to.resolve(from.relativize(file)),StandardCopyOption.COPY_ATTRIBUTES);return FileVisitResult.CONTINUE;
                        }
                    });
                    command("chown","-R",property("User"),to.toString());
                    if (Files.exists(destination)) Files.delete(destination);
                    Files.move(to,destination,StandardCopyOption.ATOMIC_MOVE);
                }
                Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
                startService();
                return Collections.singletonMap("deferred",false);
            }
            String operation=text(request,"targets");
            if (!operation.matches("[a-f0-9]{32}")) throw new IOException("操作编号无效");
            Map<String,Object> plan=Files.exists(journal)?JSON.readValue(journal.toFile(),Map.class):null;
            if (plan!=null && (!operation.equals(plan.get("id"))||!root.toString().equals(plan.get("root")))) throw new IOException("其他卸载尚未完成");

            if (action.equals("finish")) { if(plan!=null && !"done".equals(plan.get("phase"))) throw new IOException("卸载尚未完成");Files.deleteIfExists(journal);return true; }
            if (action.equals("abort")) { Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));Files.deleteIfExists(journal);return true; }
            if (plan==null) {
                bound();
                plan=new LinkedHashMap<>();plan.put("id",operation);plan.put("root",root.toString());plan.put("phase","drain");
                plan.put("unitHash",Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(unitFile))));
                plan.put("entries",new LinkedHashMap<String,Object>());plan.put("retained",new ArrayList<String>());
                plan.put("bytes",0);
                write(journal,plan);
            }
            if ("done".equals(plan.get("phase"))) return plan;
            if (Files.exists(unitFile)) {
                String actual=Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(unitFile)));
                if (!actual.equals(plan.get("unitHash"))) throw new IOException("服务定义已变化，请核实后再卸载");
            }
            if ("preview".equals(action)) {
                bound();Map<String,Object> live=maintenance(operation);plan.put("live",live);
                long busy=((Number)live.getOrDefault("busyTasks",0)).longValue()+((Number)live.getOrDefault("downloads",0)).longValue();
                plan.put("phase",busy>0?"drain":"ready");
                Map<String,String> entries=new LinkedHashMap<>();
                Path manifest=root.resolve(".rail-java-install.json");
                if (Files.isRegularFile(manifest)) {
                    for (Object item:JSON.readValue(manifest.toFile(),List.class)) {
                        Path file=Paths.get(item.toString());validate(file);
                        if (!file.startsWith(root)) throw new IOException("文件清单越界");
                        if (Files.isRegularFile(file)) entries.put(file.toString(),Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(file))));
                    }
                }
                for (String name:Arrays.asList("config.properties.sqlite","config.properties.sqlite-wal","config.properties.sqlite-shm",".rail-agent-runtime.json"))
                    addRemovalFile(entries,root.resolve(name),true);
                addRemovalFile(entries,manifest,false);
                Path dropIn=unitFile.resolveSibling(unit+".d").resolve("20-rail-java.conf");
                addRemovalFile(entries,dropIn,false);
                Properties configuration=config();
                Path jobs=Paths.get(configuration.getProperty("jobs.directory"));
                if (jobs.equals(root) || root.startsWith(jobs)) throw new IOException("结果目录范围无效");
                String identity=jobsIdentity(jobs,configuration.getProperty("jobs.directory.identity"));
                if (identity!=null) {
                    addJobsFiles(entries,jobs);
                    plan.put("jobs",jobs.toString());plan.put("jobsIdentity",identity);
                } else {
                    plan.put("retained",Collections.singletonList(jobs+"（缺少归属标识，需手动核对）"));
                }
                long bytes=0;
                for (String file:entries.keySet()) bytes+=Files.size(Paths.get(file));
                plan.put("bytes",bytes);
                plan.put("entries",entries);write(journal,plan);return plan;
            }
            if (!"uninstall".equals(action)) throw new IOException("未知操作");
            if ("ready".equals(plan.get("phase"))) {
                bound();Map<String,Object> live=maintenance(operation);
                if (((Number)live.getOrDefault("busyTasks",0)).longValue()+((Number)live.getOrDefault("downloads",0)).longValue()>0) throw new IOException("仍有任务");
                plan.put("phase","deleting");write(journal,plan);
            }
            if (Files.exists(unitFile)) {
                bound();command("systemctl","disable","--now",unit);
                if (!"0".equals(property("MainPID"))) throw new IOException("Agent 进程尚未退出，停止删除");
            }
            clearFailedState();
            Path jobs=plan.get("jobs")==null?null:Paths.get(plan.get("jobs").toString());
            if (jobs!=null && Files.exists(jobs)) {
                String identity=jobsIdentity(jobs,String.valueOf(plan.get("jobsIdentity")));
                if (identity==null) try (DirectoryStream<Path> remaining=Files.newDirectoryStream(jobs)) {
                    if (remaining.iterator().hasNext()) throw new IOException("结果目录归属标识丢失，停止删除");
                }
            }
            Path dropIn=unitFile.resolveSibling(unit+".d").resolve("20-rail-java.conf");
            Map<?,?> removal=(Map<?,?>)plan.get("entries");
            Path marker=jobs==null?null:jobs.resolve(".raw-download-directory-id");
            for (Object item:removal.keySet()) {
                Path file=Paths.get(item.toString());validate(file);
                if (!file.startsWith(root) && !(jobs!=null && file.startsWith(jobs)) && !file.equals(dropIn))
                    throw new IOException("文件清单越界");
                if (file.equals(marker)) continue;
                if (Files.exists(file,LinkOption.NOFOLLOW_LINKS)) {
                    if (!Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS)) throw new IOException("删除目标不是普通文件："+file);
                    String expected=String.valueOf(removal.get(item));
                    if (!"runtime".equals(expected) && !fileDigest(file).equals(expected))
                        throw new IOException("文件已被修改，请重新核对："+file);
                    Files.delete(file);
                }
            }
            if (marker!=null) {
                // Preserve identity if unpreviewed files appeared; report them instead.
                boolean onlyMarker=true;
                try (java.util.stream.Stream<Path> files=Files.walk(jobs)) {
                    onlyMarker=files.noneMatch(file->!Files.isDirectory(file,LinkOption.NOFOLLOW_LINKS) && !file.equals(marker));
                } catch (NoSuchFileException absent) { }
                if (onlyMarker) Files.deleteIfExists(marker);
                removeEmptyDirectories(jobs);
            }
            if (Files.exists(unitFile)) { bound();Files.delete(unitFile); }
            removeEmptyDirectories(dropIn.getParent());
            Files.deleteIfExists(root.resolve(".rail-uninstall-maintenance"));
            removeEmptyDirectories(root);
            command("systemctl","daemon-reload");
            List<String> retained=new ArrayList<>((List<String>)plan.get("retained"));
            if (Files.isDirectory(root)) try (DirectoryStream<Path> files=Files.newDirectoryStream(root)) {
                for (Path file:files) retained.add(file.toString());
            }
            if (jobs!=null && Files.exists(jobs) && !jobs.startsWith(root)) retained.add(jobs.toString());
            if (Files.exists(dropIn.getParent())) retained.add(dropIn.getParent().toString());
            plan.put("retained",retained);
            plan.put("phase","done");write(journal,plan);return plan;
        }
    }
    public static void main(String[] args) throws Exception {
        try {
            stage("Java 已启动，正在解析管理请求");
            Map<String,Object> request=JSON.readValue(Base64.getDecoder().decode(args[0]),Map.class);
            System.out.println(JSON.writeValueAsString(new AgentManager(request).execute()));
        } catch (Exception error) { error.printStackTrace(System.err);System.exit(1); }
    }
}
