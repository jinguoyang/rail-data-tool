package com.crrc.phm.download;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.hadoop.fs.FileStatus;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.LocatedFileStatus;
import org.apache.hadoop.fs.Path;
import org.apache.hadoop.fs.RemoteIterator;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.example.data.simple.SimpleGroupFactory;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.hadoop.ParquetWriter;
import org.apache.parquet.hadoop.example.ExampleParquetWriter;
import org.apache.parquet.hadoop.example.GroupReadSupport;
import org.apache.parquet.hadoop.metadata.CompressionCodecName;
import org.apache.parquet.io.api.Binary;
import org.apache.parquet.schema.MessageType;
import org.apache.parquet.schema.MessageTypeParser;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

public final class Extractor {
    private static final java.time.format.DateTimeFormatter BIN_TIME = java.time.format.DateTimeFormatter
            .ofPattern("yyyy-MM-dd_HH-mm-ss.SSS", java.util.Locale.ROOT).withZone(java.time.ZoneOffset.ofHours(8));
    static final ObjectMapper JSON = new ObjectMapper();
    private static final MessageType SCHEMA = MessageTypeParser.parseMessageType(
            "message raw_export { required binary data; required binary source_file (UTF8); required int64 source_row; }");
    private final Settings settings;
    private long lastSpaceCheck;
    private final Progress capacity;

    public static final class Source {
        public String path;
        public long size;
        public long modified;
        public String entry;
        public String sha256;

        public Source() { }

        Source(FileStatus status) {
            path = status.getPath().toString();
            size = status.getLen();
            modified = status.getModificationTime();
        }
    }

    public Extractor(Settings settings) { this(settings, () -> { }); }

    public Extractor(Settings settings, Progress capacity) {
        this.settings = settings;
        this.capacity = capacity;
    }

    private void check(ExportTask task, long deadline, java.nio.file.Path dir) throws IOException {
        if (task.cancelRequested || Thread.currentThread().isInterrupted()) throw new CancellationException("任务已取消");
        long now = System.nanoTime();
        if (now > deadline) throw new IOException("达到任务时间上限，请缩小扫描范围后重试");
        if (lastSpaceCheck == 0 || now - lastSpaceCheck >= 1000000000L) {
            checkWriteSpace(dir, 0);
            capacity.save();
            lastSpaceCheck = now;
        }
    }

    private long checkWriteSpace(java.nio.file.Path dir, long nextWrite) throws IOException {
        long usable = Files.getFileStore(dir).getUsableSpace();
        if (TaskStore.DiskSpace.belowReserve(usable, settings.minFreeBytes)
                || nextWrite > usable - settings.minFreeBytes) throw new InsufficientSpace();
        return usable - settings.minFreeBytes;
    }

    static final class InsufficientSpace extends IOException {
        InsufficientSpace() { super("导出磁盘空间不足"); }
    }

    static final class SourceMissing extends IOException {
        SourceMissing(String path, IOException cause) {
            super("所选备份路径已不存在，请重新选择 HDFS 文件或目录：" + path, cause);
        }
    }

    static final class SourceChanged extends IOException {
        SourceChanged(String path, IOException cause) {
            super("扫描期间备份文件集合或内容发生变化，请待写入或合并完成后重试"
                    + (path == null ? "" : "：" + path), cause);
        }
    }

    List<Source> discover(FileSystem fs, Path root, ExportTask task, boolean recordMissing) throws IOException {
        return discover(fs, root, task, recordMissing, Long.MAX_VALUE);
    }

    List<Source> discover(FileSystem fs, Path root, ExportTask task, boolean recordMissing, long deadline) throws IOException {
        List<Source> result = new ArrayList<>();
        java.util.Set<String> seen = new java.util.HashSet<>();
        Path qualifiedRoot = fs.makeQualified(root);
        long total = 0;
        for (String selection : task.query.scanPaths(settings)) {
            if (task.cancelRequested || Thread.currentThread().isInterrupted()) throw new CancellationException();
            if (System.nanoTime() > deadline) throw new IOException("目录枚举超过试读时间限制，请缩小所选范围");
            Path directory;
            try {
                directory = DirectoryBrowser.resolve(fs, qualifiedRoot, selection);
            } catch (java.io.FileNotFoundException e) {
                if (task.query.paths != null || task.query.hdfsPaths != null) throw new SourceMissing(selection, e);
                if (recordMissing) task.missingDates.add(selection);
                continue;
            }
            if (!fs.getFileStatus(directory).isDirectory() && !directory.getName().endsWith(".parquet")) {
                throw new IllegalArgumentException("只能选择目录或 Parquet 文件");
            }
            RemoteIterator<LocatedFileStatus> iter = fs.listFiles(directory, true);
            while (iter.hasNext()) {
                if (task.cancelRequested || Thread.currentThread().isInterrupted()) throw new CancellationException();
                if (System.nanoTime() > deadline) throw new IOException("目录枚举超过试读时间限制，请缩小所选范围");
                FileStatus f = iter.next();
                // Ignore hidden/staging paths and unfinished files, regardless of merge/data naming.
                String relative = f.getPath().toUri().getPath().substring(qualifiedRoot.toUri().getPath().length());
                boolean hidden = false;
                for (String component : relative.split("/")) {
                    if (component.startsWith(".") || component.startsWith("_")) hidden = true;
                }
                if (hidden || !f.getPath().getName().endsWith(".parquet") || f.isSymlink()) continue;
                if (!seen.add(fs.makeQualified(f.getPath()).toString())) continue;
                result.add(new Source(f));
                total = Math.addExact(total, f.getLen());
                if (result.size() > settings.maxFiles || total > settings.maxInputBytes) {
                    throw new IOException("扫描文件数或总字节数超过限制，请缩小数据范围");
                }
            }
        }
        result.sort(Comparator.comparing(source -> source.path));
        return result;
    }

    private static void unchanged(FileSystem fs, Source source) throws IOException {
        FileStatus now;
        try {
            now = fs.getFileStatus(new Path(source.path));
        } catch (java.io.FileNotFoundException e) {
            throw new SourceChanged(source.path, e);
        }
        if (now.getLen() != source.size || now.getModificationTime() != source.modified) {
            throw new SourceChanged(source.path, null);
        }
    }

    public void run(ExportTask task, java.nio.file.Path dir, Progress progress) throws IOException {
        Settings.Line line = task.executionLine == null ? task.query.resolveLine(settings) : task.executionLine;
        if (task.details == null) task.details = new ExportTask.Details();
        task.details.protocol = line == null ? null : line.protocol;
        ScanDiagnosis diagnosis = new ScanDiagnosis();
        task.details.scan = "source".equals(task.query.format) ? null : diagnosis;
        long deadline = System.nanoTime() + settings.timeoutMinutes * 60L * 1000000000;
        Path root = task.query.scanRoot(settings);
        try (FileSystem fs = FileSystem.newInstance(root.toUri(), settings.hadoop)) {
            check(task, deadline, dir);
            List<Source> sources = discover(fs, root, task, true);
            task.files = sources.size();
            task.inputBytes = sources.stream().mapToLong(s -> s.size).sum();
            task.details.sourcePreview = sources.stream().limit(12).map(s -> s.path)
                    .collect(java.util.stream.Collectors.toList());
            JSON.writerWithDefaultPrettyPrinter().writeValue(dir.resolve("sources.json").toFile(), sources);
            progress.save();
            if (sources.isEmpty()) {
                task.state = "EMPTY";
                task.details.reason = "NO_FILES";
                task.message = "所选范围内没有已完成的 Parquet 文件，请检查目录、日期或等待备份完成";
                return;
            }
            java.nio.file.Path parquet = dir.resolve("records.parquet");
            java.nio.file.Path zipPath = dir.resolve("result.zip.part");
            SimpleGroupFactory factory = new SimpleGroupFactory(SCHEMA);
            long rawBytes = 0;
            boolean original = task.query.format.equals("source");
            long from = original ? Long.MIN_VALUE : task.query.startMs();
            long until = original ? Long.MAX_VALUE : task.query.endMs();
            long originalBytes = 0;
            String finalState;
            try (ZipOutputStream zip = new ZipOutputStream(new GuardedOutput(Files.newOutputStream(zipPath), task, deadline, dir))) {
                try (BufferedWriter index = Files.newBufferedWriter(dir.resolve("index.csv"), StandardCharsets.UTF_8);
                 BufferedWriter errors = Files.newBufferedWriter(dir.resolve("errors.csv"), StandardCharsets.UTF_8);
                 ParquetWriter<Group> writer = task.query.format.equals("parquet")
                         ? ExampleParquetWriter.builder(guardedParquet(parquet, task, deadline, dir)).withConf(settings.hadoop)
                         .withType(SCHEMA).withCompressionCodec(CompressionCodecName.SNAPPY)
                         .withRowGroupSize(8 * 1024 * 1024).build() : null) {
                index.write("entry,vehicle,time_epoch_ms,type,package_order,source_file,source_row,bytes,sha256\n");
                errors.write("source_file,source_row,reason\n");
                for (Source source : sources) {
                    check(task, deadline, dir);
                    unchanged(fs, source);
                    task.message = "正在扫描文件 " + (task.completedFiles + 1) + "/" + task.files;
                    progress.save();
                    long row = 0;
                    if (!original) {
                        try (ParquetReader<Group> reader = ParquetReader.builder(new GroupReadSupport(), new Path(source.path))
                                .withConf(settings.hadoop).build()) {
                            Group group;
                            while ((group = reader.read()) != null) {
                                row++;
                                task.rows++;
                                if ((row & 255) == 1) {
                                    check(task, deadline, dir);
                                    if (Files.size(zipPath) > settings.maxOutputBytes
                                            || (writer != null && Files.size(parquet) > settings.maxOutputBytes)) {
                                        throw new IOException("导出文件超过大小限制");
                                    }
                                }
                                if (row % 5000 == 0) progress.save();
                                byte[] bytes;
                                Header header;
                                try {
                                    bytes = group.getBinary("data", 0).getBytes();
                                    header = line.parse(bytes);
                                } catch (RuntimeException e) {
                                    task.badRows++;
                                    errors.write(csv(source.path) + "," + row + "," + csv(e.getMessage()) + "\n");
                                    if (task.badRows >= 10000) {
                                        task.details.reason = "INVALID_HEADERS";
                                        throw new IOException("坏记录达到10000条，停止扫描；请核对线路包头或数据格式");
                                    }
                                    continue;
                                }
                                if (diagnosis.record(task.query, header, from, until) != Query.Match.MATCHED) continue;
                                task.matched++;
                                rawBytes = Math.addExact(rawBytes, bytes.length);
                                if (task.matched > settings.maxPackets || rawBytes > settings.maxOutputBytes) {
                                    throw new IOException("命中报文数或原始字节量超过限制，请缩小筛选范围");
                                }
                                String name = "packets/" + header.vehicle + "/" + BIN_TIME.format(java.time.Instant.ofEpochMilli(header.time)) + "_" + header.type
                                        + "_" + header.order + "_" + task.matched + ".bin";
                                if (writer == null) {
                                    zip.putNextEntry(new ZipEntry(name));
                                    zip.write(bytes);
                                    zip.closeEntry();
                                } else {
                                    writer.write(factory.newGroup().append("data", Binary.fromConstantByteArray(bytes))
                                            .append("source_file", source.path).append("source_row", row));
                                    name = "records.parquet#" + task.matched;
                                }
                                index.write(csv(name) + "," + csv(header.vehicle) + "," + header.time + "," + header.type
                                        + "," + header.order + "," + csv(source.path) + "," + row + "," + bytes.length
                                        + "," + hex(digest().digest(bytes)) + "\n");
                            }
                        } catch (java.io.FileNotFoundException e) {
                            throw new SourceChanged(source.path, e);
                        }
                    }
                    unchanged(fs, source);
                    if (original) {
                        task.message = "正在打包原始Parquet文件 " + (task.completedFiles + 1) + "/" + task.files;
                        progress.save();
                        originalBytes = Math.addExact(originalBytes, source.size);
                        if (originalBytes > settings.maxOutputBytes) throw new IOException("所选原始Parquet文件总大小超过导出限制");
                        String name = "original/" + (task.completedFiles + 1) + "/" + new Path(source.path).getName();
                        zip.putNextEntry(new ZipEntry(name));
                        java.security.MessageDigest md = digest();
                        try (InputStream input = fs.open(new Path(source.path))) {
                            byte[] buffer = new byte[65536];
                            int n;
                            long copied = 0;
                            while ((n = input.read(buffer)) >= 0) {
                                check(task, deadline, dir);
                                copied += n;
                                if (copied > source.size) throw new IOException("原始文件复制期间长度发生变化");
                                zip.write(buffer, 0, n);
                                md.update(buffer, 0, n);
                            }
                            if (copied != source.size) throw new IOException("原始文件复制不完整");
                        } catch (java.io.FileNotFoundException e) {
                            throw new SourceChanged(source.path, e);
                        }
                        zip.closeEntry();
                        unchanged(fs, source);
                        source.sha256 = hex(md.digest());
                        source.entry = name;
                    }
                    task.completedFiles++;
                    progress.save();
                }
            }
            // Re-list the frozen scope: daily merge/add/delete cannot silently produce a successful export.
            List<Source> after;
            try {
                after = discover(fs, root, task, false);
            } catch (SourceMissing | java.io.FileNotFoundException e) {
                throw new SourceChanged(null, e);
            }
            if (!sameSources(sources, after)) {
                throw new SourceChanged(null, null);
            }
            check(task, deadline, dir);
            if (!original && task.matched == 0) {
                task.state = "NO_MATCH";
                task.message = diagnosis.explainNoMatch(task.rows);
                if (task.badRows > 0 && diagnosis.earliest != null) {
                    task.message += "。另有 " + task.badRows + " 条报文无法识别";
                }
                return;
            }
            finalState = task.badRows > 0 || !task.missingDates.isEmpty() ? "PARTIAL" : "SUCCEEDED";
            task.message = "正在生成下载包及校验值";
            progress.save();
            com.fasterxml.jackson.databind.node.ObjectNode manifest = JSON.valueToTree(task);
            manifest.put("state", finalState);
            manifest.put("scope", "仅扫描所选范围的已完成文件；未校验包尾校验码；每个data行原样导出，以行首包头筛选，不拆分或拼接多包记录");
            if (original) manifest.put("scope", "直接下载所选文件及目录下全部已完成的Parquet文件，字节不变；不解析报文、不按查询条件筛选、不重写或合并");
            manifest.put("message", finalState.equals("PARTIAL") ? "存在坏记录或缺失备份日期" : "所选数据扫描完成");
            manifest.remove(java.util.Arrays.asList("sha256", "outputBytes"));
            JSON.writerWithDefaultPrettyPrinter().writeValue(dir.resolve("manifest.json").toFile(), manifest);
            JSON.writerWithDefaultPrettyPrinter().writeValue(dir.resolve("sources.json").toFile(), sources);
                for (String name : new String[]{"index.csv", "errors.csv", "sources.json", "manifest.json"}) {
                    add(zip, dir.resolve(name), name);
                }
                if (task.query.format.equals("parquet")) add(zip, parquet, "records.parquet");
            }
            task.outputBytes = Files.size(zipPath);
            if (task.outputBytes > settings.maxOutputBytes) throw new IOException("最终压缩包超过大小限制");
            task.sha256 = sha256(zipPath);
            try (java.nio.channels.FileChannel channel = java.nio.channels.FileChannel.open(zipPath, java.nio.file.StandardOpenOption.WRITE)) {
                channel.force(true);
            }
            check(task, deadline, dir);
            Files.move(zipPath, dir.resolve("result.zip"), java.nio.file.StandardCopyOption.ATOMIC_MOVE);
            task.state = finalState;
            task.message = finalState.equals("PARTIAL") ? "存在坏记录或缺失备份日期，详见清单" : original ? "所选 Parquet 文件打包完成" : "所选数据扫描完成";
        }
    }

    public interface Progress { void save() throws IOException; }

    private static boolean sameSources(List<Source> a, List<Source> b) {
        if (a.size() != b.size()) return false;
        for (int i = 0; i < a.size(); i++) {
            Source x = a.get(i), y = b.get(i);
            if (!x.path.equals(y.path) || x.size != y.size || x.modified != y.modified) return false;
        }
        return true;
    }

    private final class GuardedOutput extends java.io.FilterOutputStream {
        private final ExportTask task;
        private final long deadline;
        private final java.nio.file.Path dir;
        private long count;
        private long checked;
        private long budget;

        GuardedOutput(OutputStream out, ExportTask task, long deadline, java.nio.file.Path dir) {
            super(out);
            this.task = task;
            this.deadline = deadline;
            this.dir = dir;
        }

        private void account(int n) throws IOException {
            count += n;
            if (count > settings.maxOutputBytes) throw new IOException("下载文件超过大小限制");
            if (count - checked >= 1048576) {
                check(task, deadline, dir);
                checked = count;
            }
            if (n > budget) {
                budget = Math.min(Math.max(n, 8L * 1024 * 1024), checkWriteSpace(dir, n));
            }
            budget -= n;
        }

        @Override public void write(int b) throws IOException { account(1); out.write(b); }
        @Override public void write(byte[] b, int off, int len) throws IOException { account(len); out.write(b, off, len); }
    }

    private org.apache.parquet.io.OutputFile guardedParquet(java.nio.file.Path parquet, ExportTask task,
                                                          long deadline, java.nio.file.Path dir) throws IOException {
        org.apache.parquet.hadoop.util.HadoopOutputFile file =
                org.apache.parquet.hadoop.util.HadoopOutputFile.fromPath(new Path(parquet.toUri()), settings.hadoop);
        return new org.apache.parquet.io.OutputFile() {
            @Override public org.apache.parquet.io.PositionOutputStream create(long blockSizeHint) throws IOException {
                return guard(file.create(blockSizeHint));
            }
            @Override public org.apache.parquet.io.PositionOutputStream createOrOverwrite(long blockSizeHint) throws IOException {
                return guard(file.createOrOverwrite(blockSizeHint));
            }
            @Override public boolean supportsBlockSize() { return file.supportsBlockSize(); }
            @Override public long defaultBlockSize() { return file.defaultBlockSize(); }

            private org.apache.parquet.io.PositionOutputStream guard(org.apache.parquet.io.PositionOutputStream output) {
                GuardedOutput stream = new GuardedOutput(output, task, deadline, dir);
                return new org.apache.parquet.io.PositionOutputStream() {
                    @Override public long getPos() throws IOException { return output.getPos(); }
                    @Override public void write(int b) throws IOException { stream.write(b); }
                    @Override public void write(byte[] b, int off, int len) throws IOException { stream.write(b, off, len); }
                    @Override public void flush() throws IOException { stream.flush(); }
                    @Override public void close() throws IOException { stream.close(); }
                };
            }
        };
    }

    static String csv(String s) {
        if (s == null) s = "";
        // Spreadsheet formula injection protection; original source paths remain exact in sources.json.
        if (!s.isEmpty() && "=+-@\t\r".indexOf(s.charAt(0)) >= 0) s = "'" + s;
        return "\"" + s.replace("\"", "\"\"") + "\"";
    }

    static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] buffer = new byte[65536];
        int n;
        while ((n = in.read(buffer)) >= 0) {
            if (Thread.currentThread().isInterrupted()) throw new IOException("Interrupted");
            out.write(buffer, 0, n);
        }
    }

    private static void add(ZipOutputStream zip, java.nio.file.Path file, String name) throws IOException {
        zip.putNextEntry(new ZipEntry(name));
        try (InputStream in = Files.newInputStream(file)) { copy(in, zip); }
        zip.closeEntry();
    }

    static MessageDigest digest() {
        try { return MessageDigest.getInstance("SHA-256"); }
        catch (NoSuchAlgorithmException e) { throw new IllegalStateException(e); }
    }

    static String hex(byte[] bytes) {
        char[] digits = "0123456789abcdef".toCharArray();
        char[] text = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            text[i * 2] = digits[(bytes[i] & 255) >>> 4];
            text[i * 2 + 1] = digits[bytes[i] & 15];
        }
        return new String(text);
    }

    static String sha256(java.nio.file.Path path) throws IOException {
        MessageDigest md = digest();
        try (InputStream in = Files.newInputStream(path)) {
            byte[] buffer = new byte[65536];
            int n;
            while ((n = in.read(buffer)) >= 0) {
                if (Thread.currentThread().isInterrupted()) throw new IOException("Interrupted");
                md.update(buffer, 0, n);
            }
        }
        return hex(md.digest());
    }
}
