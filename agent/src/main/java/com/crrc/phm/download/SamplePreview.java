package com.crrc.phm.download;

import org.apache.hadoop.fs.FSDataInputStream;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.hadoop.ParquetFileReader;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.hadoop.example.GroupReadSupport;
import org.apache.parquet.hadoop.metadata.BlockMetaData;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/** Read a small number of records without creating a task or a result. */
final class SamplePreview {
    private static final int MAX_FILES = 3;
    private static final int MAX_ROWS_PER_FILE = 12;
    private static final int MAX_FOOTER_BYTES = 4 * 1024 * 1024;
    private static final int MAX_ROW_GROUP_BYTES = 32 * 1024 * 1024;

    public String protocol;
    public int files;
    public int rows;
    public int badRows;
    public int matched;
    public final ScanDiagnosis scan = new ScanDiagnosis();
    public final List<Entry> records = new ArrayList<>();
    public final List<String> issues = new ArrayList<>();
    public final List<String> sampledFiles = new ArrayList<>();

    static final class Entry {
        public String source;
        public String vehicle;
        public long time;
        public int type;
        public int order;
        public String filter;
    }

    static SamplePreview read(Settings settings, Query query) throws IOException {
        query.validateSample(settings);
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(15);
        SamplePreview preview = new SamplePreview();
        Settings.Line line = settings.lines.get(query.line);
        preview.protocol = line.protocol.name;
        ExportTask scope = new ExportTask();
        scope.query = query;
        Path root = query.scanRoot(settings);
        try (FileSystem fs = FileSystem.newInstance(root.toUri(), settings.hadoop)) {
            List<Extractor.Source> sources = new Extractor(settings).discover(fs, root, scope, false, deadline);
            preview.files = sources.size();
            int count = Math.min(preview.files, MAX_FILES);
            for (int i = 0; i < count; i++) {
                int index = count == 1 ? 0 : (int) ((long) i * (preview.files - 1) / (count - 1));
                preview.sample(settings, fs, sources.get(index), line, query, deadline);
                if (System.nanoTime() >= deadline) {
                    preview.issues.add("达到试读时间限制，已显示取得的样本");
                    break;
                }
            }
        }
        return preview;
    }

    private void sample(Settings settings, FileSystem fs, Extractor.Source source, Settings.Line line,
                        Query query, long deadline) {
        Path path = new Path(source.path);
        sampledFiles.add(source.path);
        try {
            if (source.size < 12) throw new IOException("文件长度不足");
            byte[] trailer = new byte[8];
            try (FSDataInputStream input = fs.open(path)) {
                input.readFully(source.size - trailer.length, trailer);
            }
            int footerSize = ByteBuffer.wrap(trailer).order(ByteOrder.LITTLE_ENDIAN).getInt();
            if (footerSize <= 0 || footerSize > source.size - 12 || footerSize > MAX_FOOTER_BYTES) {
                throw new IOException("文件元数据无法试读或超过试读上限");
            }
            BlockMetaData block = ParquetFileReader.readFooter(settings.hadoop, path).getBlocks().stream()
                    .filter(b -> b.getRowCount() > 0).findFirst().orElse(null);
            if (block == null) throw new IOException("文件中没有记录");
            if (block.getTotalByteSize() > MAX_ROW_GROUP_BYTES || block.getCompressedSize() > MAX_ROW_GROUP_BYTES) {
                throw new IOException("首个数据块超过 32 MiB，已跳过试读");
            }
            long from = query.sampleFrom();
            long until = query.sampleUntil();
            try (ParquetReader<Group> reader = ParquetReader.builder(new GroupReadSupport(), path)
                    .withConf(settings.hadoop).build()) {
                long limit = Math.min(block.getRowCount(), MAX_ROWS_PER_FILE);
                for (int row = 0; row < limit && System.nanoTime() < deadline; row++) {
                    Group group = reader.read();
                    if (group == null) break;
                    rows++;
                    Header header;
                    try {
                        header = line.parse(group.getBinary("data", 0).getBytes());
                    } catch (RuntimeException e) {
                        badRows++;
                        continue;
                    }
                    Entry entry = new Entry();
                    entry.source = source.path;
                    entry.vehicle = header.vehicle;
                    entry.time = header.time;
                    entry.type = header.type;
                    entry.order = header.order;
                    Query.Match match = scan.record(query, header, from, until);
                    entry.filter = match.name();
                    if (match == Query.Match.MATCHED) matched++;
                    records.add(entry);
                }
            }
        } catch (IOException | RuntimeException e) {
            issues.add(source.path + " · " + e.getMessage());
        }
    }
}
