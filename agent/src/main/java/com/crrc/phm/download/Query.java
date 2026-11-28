package com.crrc.phm.download;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;

public final class Query {
    public String line;
    public HeaderSelection header;

    /**
     * Immutable task-local header selection, independent of a line or directory.
     * @author Jin GuoYang
     * @since 2026/11/28
     */
    public static final class HeaderSelection {
        public String id, name, version;
        public CustomHeader rule;
    }

    Settings.Line resolveLine(Settings settings) {
        if (header != null) {
            if (header.id == null || !header.id.matches("[a-zA-Z0-9_-]{1,64}")
                    || header.name == null || header.name.trim().isEmpty() || header.name.length() > 100
                    || header.version == null || header.version.length() > 64 || header.rule == null)
                throw new IllegalArgumentException("请选择有效的协议包头");
            header.rule.validate();
            Settings.Line selected = new Settings.Line(header.name, null, Settings.SHARED + header.id, "", header.rule, header.name);
            selected.protocol.version = header.version;
            selected.protocol.content = Extractor.JSON.valueToTree(header.rule);
            return selected;
        }
        if ("source".equals(format) && hdfsPaths != null && (line == null || "source".equals(line))) return null;
        Settings.Line selected = settings.lines.get(line);
        if (selected == null) throw new IllegalArgumentException("请选择协议包头");
        return selected;
    }

    public String expectedProtocol;
    @com.fasterxml.jackson.annotation.JsonInclude(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL)
    public String analysisProtocol;
    @com.fasterxml.jackson.annotation.JsonInclude(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL)
    public String analysisProtocolSha256;
    public String start;
    public String end;
    public String scanStart;
    public String scanEnd;
    public List<String> paths;
    public List<String> hdfsPaths;
    public List<String> vehicles = new ArrayList<>();
    public List<Integer> types = new ArrayList<>();
    public List<Integer> packages = new ArrayList<>();
    public String format = "raw";

    public long startMs() { return time(start); }
    public long endMs() { return time(end); }

    private static long time(String text) {
        return LocalDateTime.parse(text.replace(' ', 'T')).toInstant(ZoneOffset.ofHours(8)).toEpochMilli();
    }

    public void validate(Settings s) {
        validate(s, true);
    }

    void validateSample(Settings s) {
        if (resolveLine(s) == null) throw new IllegalArgumentException("试读前请选择协议包头");
        validate(s, false);
    }

    long sampleFrom() { return start == null || start.isEmpty() ? Long.MIN_VALUE : startMs(); }
    long sampleUntil() { return end == null || end.isEmpty() ? Long.MAX_VALUE : endMs(); }

    private void validate(Settings s, boolean requireTime) {
        resolveLine(s);
        if (header != null && hdfsPaths == null) throw new IllegalArgumentException("请选择 HDFS 数据路径");
        if (header != null) { line = header.id; expectedProtocol = null; }
        else if (line == null && "source".equals(format)) line = "source";
        if (analysisProtocol != null || analysisProtocolSha256 != null) {
            if (analysisProtocol == null || analysisProtocolSha256 == null || !analysisProtocol.matches("[0-9a-f]{64}")
                    || !analysisProtocolSha256.matches("[0-9a-f]{64}")) {
                throw new IllegalArgumentException("分析协议标识或内容指纹无效");
            }
        }
        if ("source".equals(format)) {
            scanPaths(s);
            start = end = "";
            vehicles = new ArrayList<>();
            types = new ArrayList<>();
            packages = new ArrayList<>();
            expectedProtocol = null;
            return;
        }
        if (requireTime && (start == null || start.isEmpty() || end == null || end.isEmpty())) {
            throw new IllegalArgumentException("请填写报文开始和结束时间");
        }
        if (sampleFrom() >= sampleUntil()) throw new IllegalArgumentException("报文开始时间必须早于结束时间");
        scanPaths(s);
        if (vehicles == null) vehicles = new ArrayList<>();
        if (vehicles.size() > 200) throw new IllegalArgumentException("最多输入 200 个车辆编号");
        for (String v : vehicles) {
            if (v == null || !v.matches("[A-Za-z0-9_-]{1,32}")) throw new IllegalArgumentException("车辆编号格式不正确");
        }
        if (types == null || packages == null || types.size() > 256 || packages.size() > 256) throw new IllegalArgumentException("筛选项过多");
        for (Integer n : types) if (n == null || n < 0 || n > 0xffffff) throw new IllegalArgumentException("报文类型无效");
        for (Integer n : packages) if (n == null || n < 0 || n > 65535) throw new IllegalArgumentException("包序号无效");
        if (!"raw".equals(format) && !"parquet".equals(format) && !"source".equals(format)) throw new IllegalArgumentException("导出格式无效");
    }

    List<String> scanPaths(Settings settings) {
        if (hdfsPaths != null) {
            if (paths != null || scanStart != null || scanEnd != null) throw new IllegalArgumentException("数据路径参数不能混用");
            if (hdfsPaths.isEmpty() || hdfsPaths.size() > 100) throw new IllegalArgumentException("请选择 1～100 个数据路径");
            for (String path : hdfsPaths) DirectoryBrowser.validateRelative(path);
            return new ArrayList<>(new java.util.LinkedHashSet<>(hdfsPaths));
        }
        if (settings.lines.get(line).root == null) throw new IllegalArgumentException("请直接选择 HDFS 数据路径");
        if (paths == null) {
            LocalDate first = LocalDate.parse(scanStart);
            LocalDate last = LocalDate.parse(scanEnd);
            long days = ChronoUnit.DAYS.between(first, last) + 1;
            if (days < 1 || days > settings.maxDays) throw new IllegalArgumentException("旧任务扫描日期范围无效");
            List<String> dates = new ArrayList<>();
            for (int i = 0; i < days; i++) dates.add(first.plusDays(i).toString());
            return dates;
        }
        if (paths.isEmpty() || paths.size() > 100) throw new IllegalArgumentException("请选择 1～100 个数据路径");
        java.util.Set<LocalDate> dates = new java.util.HashSet<>();
        java.util.Set<String> unique = new java.util.LinkedHashSet<>();
        for (String path : paths) {
            DirectoryBrowser.validateRelative(path);
            String first = path.split("/", 2)[0];
            if (!first.matches("[0-9]{4}-[0-9]{2}-[0-9]{2}")) throw new IllegalArgumentException("请选择线路日期目录下的数据");
            dates.add(LocalDate.parse(first));
            unique.add(path);
        }
        if (dates.size() > settings.maxDays) throw new IllegalArgumentException("最多选择 " + settings.maxDays + " 个备份日期");
        return new ArrayList<>(unique);
    }

    org.apache.hadoop.fs.Path scanRoot(Settings settings) {
        if (header != null || (hdfsPaths != null && (line == null || "source".equals(line))))
            return new org.apache.hadoop.fs.Path(settings.browseRoot == null ? "/" : settings.browseRoot);
        Settings.Line configured = settings.lines.get(line);
        if (configured == null) throw new IllegalArgumentException("请选择协议包头");
        String lineRoot = configured.root;
        String root = hdfsPaths != null && settings.browseRoot != null ? settings.browseRoot : lineRoot;
        if (root == null) throw new IllegalArgumentException("请直接选择 HDFS 数据路径");
        return new org.apache.hadoop.fs.Path(root);
    }

    boolean allVehicles() {
        return vehicles == null || vehicles.isEmpty();
    }

    public boolean matches(Header h) {
        return matches(h, startMs(), endMs());
    }

    public boolean matches(Header h, long from, long until) {
        return filter(h, from, until) == Match.MATCHED;
    }

    enum Match { TIME, VEHICLE, TYPE, PACKAGE, MATCHED }

    Match filter(Header h, long from, long until) {
        if (h.time < from || h.time >= until) return Match.TIME;
        if (!allVehicles() && !vehicles.contains(h.vehicle)) return Match.VEHICLE;
        if (!types.isEmpty() && !types.contains(h.type)) return Match.TYPE;
        if (!packages.isEmpty() && !packages.contains(h.order)) return Match.PACKAGE;
        return Match.MATCHED;
    }
}
