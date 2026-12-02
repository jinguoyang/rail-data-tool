package com.crrc.phm.download;

import org.apache.hadoop.fs.FileStatus;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.hadoop.fs.RemoteIterator;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Locale;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Read-only browsing of configured backup roots, without arbitrary HDFS path access. */
final class DirectoryBrowser {
    static Map<String, Object> list(Settings settings, String lineId, String relative) throws IOException {
        return list(settings, lineId, relative, null, null, null);
    }

    static Map<String, Object> list(Settings settings, String lineId, String relative,
                                    String pageArg, String sizeArg, String query) throws IOException {
        boolean paged = pageArg != null || sizeArg != null || query != null;
        int page = pageArg == null ? 1 : Integer.parseInt(pageArg);
        int size = sizeArg == null ? 100 : Integer.parseInt(sizeArg);
        if (page < 1 || size < 1 || size > 1000) throw new IllegalArgumentException("无效的目录分页参数");
        Settings.Line line = lineId == null || lineId.isEmpty() ? null : settings.lines.get(lineId);
        if (line == null && lineId != null && !lineId.isEmpty()) throw new IllegalArgumentException("未知线路");
        if (relative == null) relative = "";
        if (!relative.isEmpty()) validateRelative(relative);
        Path root = new Path(settings.browseRoot == null ? (line == null ? "/" : line.root) : settings.browseRoot);
        return listDirectory(settings, relative, root, paged, page, size, query);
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

    private static Map<String, Object> listDirectory(Settings settings, String relative, Path root,
                                                     boolean paged, int page, int size, String query) throws IOException {
        List<FileStatus> matches = new ArrayList<>();
        String filter = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        boolean truncated = false;
        try (FileSystem fs = FileSystem.newInstance(root.toUri(), settings.hadoop)) {
            Path directory = resolve(fs, root, relative);
            if (!fs.getFileStatus(directory).isDirectory()) throw new IllegalArgumentException("所选路径不是目录");
            RemoteIterator<? extends FileStatus> it = paged ? fs.listStatusIterator(directory) : fs.listLocatedStatus(directory);
            while (it.hasNext()) {
                FileStatus status = it.next();
                String name = status.getPath().getName();
                if (name.startsWith(".") || name.startsWith("_") || status.isSymlink()
                        || !name.toLowerCase(Locale.ROOT).contains(filter)) continue;
                if (!paged && matches.size() == 1000) {
                    truncated = true;
                    break;
                }
                matches.add(status);
            }
        }
        Comparator<FileStatus> byName = Comparator.comparing(status -> status.getPath().getName());
        Comparator<FileStatus> byDisplayName = Comparator.comparing(status ->
                status.getPath().getName().toLowerCase(Locale.ROOT));
        matches.sort(paged ? Comparator.comparing((FileStatus status) -> !status.isDirectory())
                .thenComparing(byDisplayName).thenComparing(byName) : byName);
        int total = matches.size();
        int pages = total == 0 ? 1 : (total - 1) / size + 1;
        page = Math.min(page, pages);
        int from = paged ? (page - 1) * size : 0;
        int to = paged ? from + Math.min(size, total - from) : total;
        List<Map<String, Object>> entries = new ArrayList<>(to - from);
        for (FileStatus status : matches.subList(from, to)) {
            String name = status.getPath().getName();
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("name", name);
            entry.put("path", relative.isEmpty() ? name : relative + "/" + name);
            entry.put("directory", status.isDirectory());
            entry.put("bytes", status.getLen());
            entry.put("modified", status.getModificationTime());
            entries.add(entry);
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("path", relative);
        result.put("root", root.toString());
        result.put("entries", entries);
        result.put("truncated", truncated);
        if (paged) {
            result.put("page", page);
            result.put("pages", pages);
            result.put("total", total);
        }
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
