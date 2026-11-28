package com.crrc.phm.download;

import org.apache.hadoop.fs.FileStatus;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.hadoop.fs.RemoteIterator;
import org.apache.hadoop.fs.LocatedFileStatus;
import java.io.IOException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Read-only browsing of configured backup roots, without arbitrary HDFS path access. */
final class DirectoryBrowser {
    static Map<String, Object> list(Settings settings, String lineId, String relative) throws IOException {
        Settings.Line line = lineId == null || lineId.isEmpty() ? null : settings.lines.get(lineId);
        if (line == null && lineId != null && !lineId.isEmpty()) throw new IllegalArgumentException("未知线路");
        if (relative == null) relative = "";
        if (!relative.isEmpty()) validateRelative(relative);
        Path root = new Path(settings.browseRoot == null ? (line == null ? "/" : line.root) : settings.browseRoot);
        return listDirectory(settings, relative, root);
    }

    static void probe(Settings settings, String lineId) throws IOException {
        String configuredRoot;
        if (lineId == null) {
            configuredRoot = settings.browseRoot == null ? "/" : settings.browseRoot;
        } else {
            Settings.Line line = settings.lines.get(lineId);
            if (line == null) throw new IllegalArgumentException("未知线路");
            configuredRoot = line.root == null ? settings.browseRoot : line.root;
            if (configuredRoot == null) throw new IllegalArgumentException("线路未配置 HDFS 根目录");
        }
        Path root = new Path(configuredRoot);
        try (FileSystem fs = FileSystem.newInstance(root.toUri(), settings.hadoop)) {
            if (!fs.getFileStatus(root).isDirectory()) throw new IllegalArgumentException("HDFS 根路径不是目录");
            fs.listLocatedStatus(root).hasNext();
        }
    }

    static void validateRelative(String relative) {
        if (relative == null || relative.isEmpty() || relative.length() > 2048 || relative.startsWith("/") || relative.contains("\\") || relative.contains(":")) {
            throw new IllegalArgumentException("目录路径无效");
        }
        if (!relative.isEmpty()) for (String part : relative.split("/", -1)) {
            if (part.isEmpty() || part.startsWith(".") || part.startsWith("_") || part.indexOf('\0') >= 0) {
                throw new IllegalArgumentException("目录路径无效");
            }
        }
    }

    static Map<String, Object> listDirectory(Settings settings, String relative, Path root) throws IOException {
        List<Map<String, Object>> entries = new ArrayList<>();
        boolean truncated = false;
        try (FileSystem fs = FileSystem.newInstance(root.toUri(), settings.hadoop)) {
            Path directory = resolve(fs, root, relative);
            if (!fs.getFileStatus(directory).isDirectory()) throw new IllegalArgumentException("所选路径不是目录");
            RemoteIterator<LocatedFileStatus> it = fs.listLocatedStatus(directory);
            while (it.hasNext()) {
                FileStatus status = it.next();
                String name = status.getPath().getName();
                if (name.startsWith(".") || name.startsWith("_") || status.isSymlink()) continue;
                if (entries.size() >= 1000) { truncated = true; break; }
                Map<String, Object> entry = new LinkedHashMap<>();
                entry.put("name", name);
                entry.put("path", relative.isEmpty() ? name : relative + "/" + name);
                entry.put("directory", status.isDirectory());
                entry.put("bytes", status.getLen());
                entry.put("modified", status.getModificationTime());
                entries.add(entry);
            }
        }
        entries.sort(java.util.Comparator.comparing(e -> e.get("name").toString()));
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("path", relative);
        result.put("root", root.toString());
        result.put("entries", entries);
        result.put("truncated", truncated);
        return result;
    }

    static Path resolve(FileSystem fs, Path root, String relative) throws IOException {
        Path path = fs.makeQualified(root);
        if (relative.isEmpty()) return path;
        validateRelative(relative);
        for (String part : relative.split("/")) {
            path = new Path(path, part);
            if (fs.getFileLinkStatus(path).isSymlink()) throw new IllegalArgumentException("不允许访问符号链接");
        }
        return path;
    }
}
