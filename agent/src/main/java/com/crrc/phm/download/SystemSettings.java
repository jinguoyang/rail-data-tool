package com.crrc.phm.download;

import java.io.IOException;
import java.io.Reader;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Properties;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/** Edits the startup properties without changing the settings used by currently running tasks. */
final class SystemSettings {
    private final Path file;
    private final SiteConfiguration database;
    private final Path activeJobs;
    private final String activeRevision;

    SystemSettings(Path file, Path activeJobs) throws IOException {
        this(file, activeJobs, null);
    }

    SystemSettings(Path file, Path activeJobs, SiteConfiguration database) throws IOException {
        this.file = file.toAbsolutePath();
        this.database = database;
        this.activeJobs = activeJobs;
        activeRevision = revision();
    }

    public static final class View {
        public String revision, activeJobs;
        public boolean pendingRestart;
        public Map<String, String> values = new LinkedHashMap<>();
        public List<Line> lines = new ArrayList<>();
        public List<Settings.Protocol> protocols = new ArrayList<>();
        public List<String> parsers;
    }

    public static final class Line {
        public String id, name, city, parser;
    }

    synchronized View view() throws IOException {
        return view(read(), revision());
    }

    static final class Retention {
        public final int days;
        public final long bytes;

        Retention(int days, long bytes) {
            this.days = days;
            this.bytes = bytes;
        }
    }

    synchronized Retention savedRetention(Settings active) {
        try {
            Properties properties = read();
            int days = Integer.parseInt(properties.getProperty("retention.days", String.valueOf(active.retentionDays)));
            long bytes = Long.parseLong(properties.getProperty("retention.bytes", String.valueOf(active.retentionBytes)));
            if (days > 0 && bytes > 0) return new Retention(days, bytes);
        } catch (IOException | IllegalArgumentException ignored) {
            // Keep the export page available if the saved configuration cannot be read.
        }
        return new Retention(active.retentionDays, active.retentionBytes);
    }

    private View view(Properties p, String revision) throws IOException {
        Settings s = Settings.fromProperties(p);
        View result = new View();
        result.revision = revision;
        result.activeJobs = activeJobs.toString();
        result.pendingRestart = !activeRevision.equals(revision);
        Map<String,String> v = result.values;
        v.put("hdfs.browse.root", s.browseRoot == null ? "" : s.browseRoot);
        v.put("jobs.directory", s.jobs.toString());
        v.put("retention.days", String.valueOf(s.retentionDays));
        v.put("retention.bytes", String.valueOf(s.retentionBytes));
        v.put("limits.free.bytes", String.valueOf(s.minFreeBytes));
        v.put("disk.warn.free.percent", String.valueOf(s.warningFreePercent));
        v.put("disk.warn.free.bytes", String.valueOf(s.warningFreeBytes));
        result.protocols.addAll(s.protocols.values());
        java.util.Set<String> protocolIds = new java.util.HashSet<>(s.protocols.keySet());
        s.lines.forEach((id, line) -> {
            Line item = new Line();
            item.id = id;
            item.name = line.name;
            item.city = line.city;
            item.parser = line.parser;
            if ("custom".equals(line.parser)) {
                Settings.Protocol protocol = new Settings.Protocol();
                String base = "legacy-" + id.substring(0, Math.min(50, id.length()));
                protocol.id = base;
                for (int suffix = 2; !protocolIds.add(protocol.id); suffix++) protocol.id = base + "-" + suffix;
                protocol.name = line.name + "（原包头）";
                protocol.rule = line.customHeader;
                result.protocols.add(protocol);
                item.parser = Settings.SHARED + protocol.id;
            }
            result.lines.add(item);
        });
        result.parsers = Stream.of(Header.Parser.values()).map(preset -> preset.name().toLowerCase(Locale.ROOT))
                .collect(Collectors.toList());
        return result;
    }

    synchronized View save(View input) throws IOException {
        String revision = revision();
        if (!revision.equals(input.revision)) throw new IllegalStateException("配置已被修改，请刷新后重试");
        Properties p = read();
        View current = view(p, revision);
        if (input.values == null || !input.values.keySet().equals(current.values.keySet())
                || input.lines == null || input.lines.isEmpty() || input.lines.size() > 100
                || input.protocols == null || input.protocols.size() > 200) {
            throw new IllegalArgumentException("配置字段不完整或线路数量超限");
        }
        for (Map.Entry<String, String> entry : input.values.entrySet()) {
            String value = clean(entry.getValue(), 2048);
            if (value.isEmpty()) throw new IllegalArgumentException("配置不能为空：" + entry.getKey());
            p.setProperty(entry.getKey(), value);
        }
        safeNewHdfsRoot(p.getProperty("hdfs.browse.root"), current.values.get("hdfs.browse.root"));
        List<String> protocolIds = new ArrayList<>();
        p.keySet().removeIf(key -> key.toString().startsWith("header."));
        for (Settings.Protocol protocol : input.protocols) {
            String id = clean(protocol.id, 64);
            String name = clean(protocol.name, 100);
            if (!id.matches("[a-zA-Z0-9_-]+") || protocolIds.contains(id) || name.isEmpty() || protocol.rule == null) {
                throw new IllegalArgumentException("请填写有效且唯一的包头协议 ID、名称及规则");
            }
            protocol.rule.validate();
            protocolIds.add(id);
            p.setProperty("header." + id + ".name", name);
            p.setProperty("header." + id + ".rule", Extractor.JSON.writeValueAsString(protocol.rule));
        }
        p.setProperty("header.ids", String.join(",", protocolIds));
        List<String> ids = new ArrayList<>();
        for (Line line : input.lines) {
            String id = clean(line.id, 64);
            if (!id.matches("[a-zA-Z0-9_-]+") || ids.contains(id)) throw new IllegalArgumentException("线路 ID 无效或重复");
            ids.add(id);
            String prefix = "line." + id + ".";
            String name = clean(line.name, 100);
            if (name.isEmpty()) throw new IllegalArgumentException("线路名称不能为空");
            p.setProperty(prefix + "name", name);
            p.setProperty(prefix + "city", clean(line.city, 50));
            String parser = clean(line.parser, 71);
            if ("custom".equals(parser)) throw new IllegalArgumentException("请先创建包头协议，再分配给线路：" + id);
            p.setProperty(prefix + "parser", parser);
            p.remove(prefix + "header");
        }
        p.setProperty("lines", String.join(",", ids));
        Settings next = Settings.fromProperties(p);
        if (!next.jobs.equals(activeJobs.toAbsolutePath().normalize())) {
            JobsDirectory.Check check = checkDirectory(input.values.get("jobs.directory"), next.minFreeBytes);
            if (!check.ready) throw new IllegalArgumentException("目标空间不足，复制现有任务后达不到磁盘安全余量");
            if (check.migrationRequired) p.setProperty("jobs.directory.identity", JobsDirectory.ensureIdentity(activeJobs));
        }
        if (database != null) {
            database.write(p, revision);
            return view(p, revision());
        }
        StringWriter text = new StringWriter();
        p.store(text, "Raw download service");
        if (!revision.equals(revision())) throw new IllegalStateException("配置已被修改，请刷新后重试");
        Path staging = Files.createTempFile(file.getParent(), ".settings-", ".tmp");
        try {
            if (Files.getFileStore(file).supportsFileAttributeView("posix")) {
                Files.setPosixFilePermissions(staging, Files.getPosixFilePermissions(file));
            }
            Files.write(staging, text.toString().getBytes(StandardCharsets.UTF_8));
            Files.copy(file, file.resolveSibling(file.getFileName() + ".previous"), StandardCopyOption.REPLACE_EXISTING,
                    StandardCopyOption.COPY_ATTRIBUTES);
            Files.move(staging, file, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(staging);
        }
        return view(p, revision());
    }

    JobsDirectory.Check checkDirectory(String directory, long minimum) throws IOException {
        return JobsDirectory.check(activeJobs, clean(directory, 2048), minimum);
    }

    private Properties read() throws IOException {
        if (database != null) return database.read();
        Properties p = new Properties();
        try (Reader reader = Files.newBufferedReader(file, StandardCharsets.UTF_8)) { p.load(reader); }
        return p;
    }

    private String revision() throws IOException {
        if (database != null) return database.revision();
        if (Files.isSymbolicLink(file) || !Files.isRegularFile(file) || Files.size(file) > 1024 * 1024) {
            throw new IOException("配置文件不可安全读取");
        }
        return Extractor.sha256(file);
    }

    private static String clean(String value, int length) {
        if (value == null) return "";
        if (value.length() > length || value.chars().anyMatch(Character::isISOControl)) throw new IllegalArgumentException("配置项内容无效");
        return value.trim();
    }

    private static void safeNewHdfsRoot(String value, String old) {
        if (value == null || value.isEmpty() || value.equals(old)) return;
        java.net.URI uri = new org.apache.hadoop.fs.Path(value).toUri();
        String scheme = uri.getScheme();
        if (!uri.getPath().startsWith("/") || (scheme != null && !scheme.equals("hdfs") && !scheme.equals("viewfs"))) {
            throw new IllegalArgumentException("HDFS 数据目录必须为绝对路径或 hdfs/viewfs URI");
        }
    }
}
