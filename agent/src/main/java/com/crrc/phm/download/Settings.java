package com.crrc.phm.download;

import org.apache.hadoop.conf.Configuration;
import org.apache.hadoop.fs.Path;

import java.io.IOException;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Properties;

public final class Settings {
    public String bind = "127.0.0.1";
    public int port = 8099;
    public String browseRoot;
    public java.nio.file.Path jobs = Paths.get("data/jobs").toAbsolutePath();
    String jobsIdentity;
    public int maxDays = 31;
    public int maxJobs = 1000;
    public int maxQueued = 8;
    public int maxFiles = 20000;
    public long maxInputBytes = 200L * 1024 * 1024 * 1024;
    public long maxOutputBytes = 20L * 1024 * 1024 * 1024;
    public long minFreeBytes = 10_000_000_000L;
    public int warningFreePercent = 10;
    public long warningFreeBytes;
    public long maxPackets = 1000000;
    public int timeoutMinutes = 120;
    public int retentionDays = 3;
    public long retentionBytes = 10000000000L;
    public final Map<String, Line> lines = java.util.Collections.synchronizedMap(new LinkedHashMap<>());
    public final Configuration hadoop = new Configuration();
    final Map<String, Protocol> protocols = new LinkedHashMap<>();
    static final String SHARED = "shared:";

    public static final class Protocol {
        public String id, name;
        public CustomHeader rule;
    }

    public static final class Line {
        public final String name;
        public final String root;
        public final String parser;
        public final String city;
        final Header.Parser headerParser;
        final CustomHeader customHeader;
        final ProtocolSnapshot protocol;

        public Line(String name, String root, String parser) {
            this(name, root, parser, "", null, parser);
        }

        Line(String name, String root, String parser, String city, CustomHeader customHeader, String protocolName) {
            this.headerParser = customHeader == null ? Header.Parser.resolve(parser) : null;
            this.customHeader = customHeader;
            this.name = name;
            this.root = root;
            this.parser = parser;
            this.city = city;
            String protocolId = parser.startsWith(SHARED) ? parser.substring(SHARED.length()) : parser;
            this.protocol = ProtocolSnapshot.capture(protocolId, protocolName, customHeader);
        }

        Header parse(byte[] bytes) {
            return customHeader == null ? headerParser.parse(bytes) : customHeader.parse(bytes);
        }
    }

    public static Settings load(java.nio.file.Path path) throws IOException {
        Properties p = new Properties();
        try (Reader r = Files.newBufferedReader(path, StandardCharsets.UTF_8)) {
            p.load(r);
        }
        return fromProperties(p);
    }

    static Settings fromProperties(Properties p) throws IOException {
        Settings s = new Settings();
        s.bind = p.getProperty("http.bind", s.bind);
        s.browseRoot = p.getProperty("hdfs.browse.root");
        s.port = Integer.parseInt(p.getProperty("http.port", "8099"));
        if (s.port < 1 || s.port > 65535) throw new IllegalArgumentException("HTTP 端口超出范围");
        s.jobs = Paths.get(p.getProperty("jobs.directory", "data/jobs")).toAbsolutePath().normalize();
        s.jobsIdentity = p.getProperty("jobs.directory.identity");
        s.maxDays = positive(p, "limits.scan.days", s.maxDays);
        s.maxJobs = positive(p, "limits.retained.jobs", s.maxJobs);
        s.maxQueued = positive(p, "limits.queued.jobs", s.maxQueued);
        s.maxFiles = positive(p, "limits.files", s.maxFiles);
        s.timeoutMinutes = positive(p, "limits.task.minutes", s.timeoutMinutes);
        s.retentionDays = positive(p, "retention.days", s.retentionDays);
        s.retentionBytes = Long.parseLong(p.getProperty("retention.bytes", Long.toString(s.retentionBytes)));
        s.maxInputBytes = Long.parseLong(p.getProperty("limits.input.bytes", Long.toString(s.maxInputBytes)));
        s.maxOutputBytes = Long.parseLong(p.getProperty("limits.output.bytes", Long.toString(s.maxOutputBytes)));
        s.minFreeBytes = Long.parseLong(p.getProperty("limits.free.bytes", Long.toString(s.minFreeBytes)));
        s.warningFreePercent = Integer.parseInt(p.getProperty("disk.warn.free.percent", "10"));
        s.warningFreeBytes = Long.parseLong(p.getProperty("disk.warn.free.bytes", "0"));
        if (s.warningFreePercent < 0 || s.warningFreePercent > 100 || s.warningFreeBytes < 0) {
            throw new IllegalArgumentException("磁盘告警百分比须为 0～100，告警容量不能为负数");
        }
        s.maxPackets = Long.parseLong(p.getProperty("limits.packets", Long.toString(s.maxPackets)));
        if (s.retentionBytes <= 0 || s.maxInputBytes <= 0 || s.maxOutputBytes <= 0 || s.minFreeBytes < 0 || s.maxPackets <= 0) {
            throw new IllegalArgumentException("Invalid byte/packet limits");
        }
        String confDir = p.getProperty("hadoop.conf.dir", "");
        if (!confDir.isEmpty()) {
            for (String name : new String[]{"core-site.xml", "hdfs-site.xml"}) {
                java.nio.file.Path xml = Paths.get(confDir, name);
                if (!Files.isRegularFile(xml)) throw new IOException("Missing Hadoop config: " + xml);
                s.hadoop.addResource(new Path(xml.toUri()));
            }
        }
        s.hadoop.setInt("ipc.client.connect.timeout", 15000);
        s.hadoop.setInt("ipc.client.connect.max.retries", 2);
        s.hadoop.setInt("dfs.client.socket-timeout", 60000);
        s.hadoop.setInt("ipc.client.rpc-timeout.ms", 60000);
        s.hadoop.setInt("dfs.client.retry.max.attempts", 3);
        Properties catalog = p.containsKey("header.ids") ? p : defaultProtocols();
        String protocolIds = catalog.getProperty("header.ids", "").trim();
        if (!protocolIds.isEmpty()) for (String id : protocolIds.split(",")) {
            Protocol protocol = new Protocol();
            protocol.id = id.trim();
            if (!protocol.id.matches("[a-zA-Z0-9_-]{1,64}")) throw new IllegalArgumentException("包头协议 ID 无效");
            String prefix = "header." + protocol.id + ".";
            protocol.name = catalog.getProperty(prefix + "name", protocol.id);
            protocol.rule = Extractor.JSON.readValue(catalog.getProperty(prefix + "rule", "{}"), CustomHeader.class);
            protocol.rule.validate();
            if (s.protocols.put(protocol.id, protocol) != null) throw new IllegalArgumentException("包头协议 ID 重复：" + protocol.id);
        }
        for (String id : p.getProperty("lines", "").split(",")) {
            id = id.trim();
            if (id.isEmpty()) continue;
            if (!id.matches("[a-zA-Z0-9_-]+")) throw new IllegalArgumentException("Invalid line ID");
            String root = p.getProperty("line." + id + ".root");
            if (root == null && s.browseRoot == null) throw new IllegalArgumentException("Missing HDFS root: " + id);
            String parser = p.getProperty("line." + id + ".parser", id);
            CustomHeader customHeader = null;
            String protocolName = parser;
            if ("custom".equals(parser)) {
                customHeader = Extractor.JSON.readValue(p.getProperty("line." + id + ".header", "{}"), CustomHeader.class);
                customHeader.validate();
                protocolName = p.getProperty("line." + id + ".name", id) + "自定义包头";
            } else if (parser.startsWith(SHARED)) {
                Protocol protocol = s.protocols.get(parser.substring(SHARED.length()));
                if (protocol == null) throw new IllegalArgumentException("线路引用的包头协议不存在：" + id);
                customHeader = protocol.rule;
                protocolName = protocol.name;
            }
            Line previous = s.lines.put(id, new Line(p.getProperty("line." + id + ".name", id), root,
                    parser, p.getProperty("line." + id + ".city", "").trim(), customHeader, protocolName));
            if (previous != null) throw new IllegalArgumentException("线路 ID 重复：" + id);
        }
        return s;
    }

    private static Properties defaultProtocols() throws IOException {
        Properties presets = new Properties();
        try (Reader reader = new InputStreamReader(Settings.class.getResourceAsStream("/header-presets.properties"),
                StandardCharsets.UTF_8)) {
            presets.load(reader);
        }
        return presets;
    }

    private static int positive(Properties p, String key, int fallback) {
        int n = Integer.parseInt(p.getProperty(key, Integer.toString(fallback)));
        if (n <= 0) throw new IllegalArgumentException(key + " must be positive");
        return n;
    }
}
