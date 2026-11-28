package com.crrc.phm.download;

import org.apache.hadoop.fs.FSDataInputStream;
import org.apache.hadoop.fs.FileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.parquet.column.ColumnDescriptor;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.hadoop.ParquetFileReader;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.hadoop.example.GroupReadSupport;
import org.apache.parquet.hadoop.metadata.BlockMetaData;
import org.apache.parquet.hadoop.metadata.ParquetMetadata;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/** Read bounded leading records and footer metadata without creating an export task. */
final class SamplePreview {
    private static final int MAX_FILES = 3;
    private static final int MAX_ROWS = 20;
    private static final int MAX_FOOTER_BYTES = 4 * 1024 * 1024;
    private static final int MAX_ROW_GROUP_BYTES = 32 * 1024 * 1024;

    public String protocol;
    public int files;
    public int rows;
    public int badRows;
    public int matched;
    public final int rowLimit = MAX_ROWS;
    public final int metadataLimit = MAX_FILES;
    public boolean truncated;
    public final ScanDiagnosis scan = new ScanDiagnosis();
    public final List<Entry> records = new ArrayList<>();
    public final List<String> issues = new ArrayList<>();
    public final List<String> sampledFiles = new ArrayList<>();
    public final List<FileInfo> fileMetadata = new ArrayList<>();

    static final class Entry {
        public String source;
        public long row;
        public Integer bytes;
        public String vehicle;
        public Long time;
        public Integer type;
        public Integer order;
        public String filter;
        public String error;
        public String dataPreview;
        public boolean dataTruncated;
    }

    /**
     * Footer information and the sampling outcome for one source file.
     * @author Jin GuoYang
     * @since 2026/11/28
     */
    static final class FileInfo {
        public String source;
        public long bytes;
        public long modified;
        public Long rows;
        public int sampledRows;
        public String createdBy;
        public String note;
        public java.util.Map<String, String> keyValues;
        public final List<String> compression = new ArrayList<>();
        public final List<ColumnInfo> columns = new ArrayList<>();
        public final List<RowGroupInfo> rowGroups = new ArrayList<>();
    }

    /**
     * A Parquet leaf column, including its logical type and nesting levels.
     * @author Jin GuoYang
     * @since 2026/11/28
     */
    static final class ColumnInfo {
        public String name, physicalType, logicalType, repetition;
        public int definitionLevel, repetitionLevel;
    }

    /**
     * Row-group sizes obtained from the footer without reading row payloads.
     * @author Jin GuoYang
     * @since 2026/11/28
     */
    static final class RowGroupInfo {
        public int index;
        public long rows, bytes, compressedBytes;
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
            for (int i = 0; i < Math.min(preview.files, MAX_FILES); i++) {
                if (System.nanoTime() >= deadline) {
                    preview.issues.add("达到试读时间限制，已显示取得的样本");
                    break;
                }
                preview.sample(settings, fs, sources.get(i), line, query, deadline);
            }
        }
        preview.truncated = preview.files > preview.fileMetadata.size()
                || preview.fileMetadata.stream().anyMatch(f -> f.rows == null || f.rows > f.sampledRows);
        return preview;
    }

    private void sample(Settings settings, FileSystem fs, Extractor.Source source, Settings.Line line,
                        Query query, long deadline) {
        Path path = new Path(source.path);
        FileInfo info = new FileInfo();
        info.source = source.path;
        info.bytes = source.size;
        info.modified = source.modified;
        fileMetadata.add(info);
        try {
            if (source.size < 12) throw new IOException("文件长度不足");
            byte[] trailer = new byte[8];
            try (FSDataInputStream input = fs.open(path)) {
                input.readFully(source.size - trailer.length, trailer);
            }
            int footerSize = ByteBuffer.wrap(trailer).order(ByteOrder.LITTLE_ENDIAN).getInt();
            if (footerSize <= 0 || footerSize > source.size - 12 || footerSize > MAX_FOOTER_BYTES) {
                throw new IOException("文件元数据无法试读或超过 4 MiB 上限");
            }
            ParquetMetadata footer = ParquetFileReader.readFooter(settings.hadoop, path);
            metadata(info, footer);
            if (info.rows == 0) {
                info.note = "空文件，无记录可试读";
                return;
            }
            if (rows >= MAX_ROWS) {
                info.note = "已达 20 行上限，仅读取元数据";
                return;
            }
            long limit = 0;
            for (BlockMetaData block : footer.getBlocks()) {
                if (block.getRowCount() == 0) continue;
                if (block.getTotalByteSize() > MAX_ROW_GROUP_BYTES || block.getCompressedSize() > MAX_ROW_GROUP_BYTES) {
                    info.note = "第 " + (footer.getBlocks().indexOf(block) + 1) + " 个行组超过 32 MiB，已停止读取后续行";
                    issues.add(source.path + " · " + info.note);
                    break;
                }
                limit += Math.min(block.getRowCount(), MAX_ROWS - rows - limit);
                if (limit >= MAX_ROWS - rows) break;
            }
            if (limit == 0) return;
            long from = query.sampleFrom();
            long until = query.sampleUntil();
            sampledFiles.add(source.path);
            try (ParquetReader<Group> reader = ParquetReader.builder(new GroupReadSupport(), path)
                    .withConf(settings.hadoop).build()) {
                for (int row = 0; row < limit && System.nanoTime() < deadline; row++) {
                    Group group = reader.read();
                    if (group == null) break;
                    rows++;
                    info.sampledRows++;
                    Entry entry = new Entry();
                    entry.source = source.path;
                    entry.row = row + 1;
                    records.add(entry);
                    try {
                        byte[] bytes = group.getBinary("data", 0).getBytes();
                        entry.bytes = bytes.length;
                        entry.dataPreview = Extractor.hex(java.util.Arrays.copyOf(bytes, Math.min(bytes.length, 128)));
                        entry.dataTruncated = bytes.length > 128;
                        Header header = line.parse(bytes);
                        entry.vehicle = header.vehicle;
                        entry.time = header.time;
                        entry.type = header.type;
                        entry.order = header.order;
                        Query.Match match = scan.record(query, header, from, until);
                        entry.filter = "source".equals(query.format) ? "UNFILTERED" : match.name();
                        if (!"source".equals(query.format) && match == Query.Match.MATCHED) matched++;
                    } catch (RuntimeException e) {
                        badRows++;
                        entry.filter = "INVALID";
                        entry.error = e.getMessage();
                    }
                }
            }
            if (System.nanoTime() >= deadline) {
                info.note = "达到试读时间限制，已保留读取到的记录";
                issues.add(source.path + " · " + info.note);
            }
        } catch (IOException | RuntimeException e) {
            info.note = e.getMessage();
            issues.add(source.path + " · " + info.note);
        }
    }

    private static void metadata(FileInfo info, ParquetMetadata footer) {
        org.apache.parquet.hadoop.metadata.FileMetaData file = footer.getFileMetaData();
        info.createdBy = file.getCreatedBy();
        info.keyValues = new java.util.TreeMap<>(file.getKeyValueMetaData());
        info.rows = 0L;
        java.util.Set<String> codecs = new java.util.TreeSet<>();
        for (BlockMetaData block : footer.getBlocks()) {
            RowGroupInfo group = new RowGroupInfo();
            group.index = info.rowGroups.size() + 1;
            group.rows = block.getRowCount();
            group.bytes = block.getTotalByteSize();
            group.compressedBytes = block.getCompressedSize();
            info.rowGroups.add(group);
            info.rows = Math.addExact(info.rows, group.rows);
            block.getColumns().forEach(column -> codecs.add(column.getCodec().name()));
        }
        info.compression.addAll(codecs);
        for (ColumnDescriptor descriptor : file.getSchema().getColumns()) {
            ColumnInfo column = new ColumnInfo();
            column.name = String.join(".", descriptor.getPath());
            column.physicalType = descriptor.getPrimitiveType().getPrimitiveTypeName().name();
            org.apache.parquet.schema.LogicalTypeAnnotation logical = descriptor.getPrimitiveType().getLogicalTypeAnnotation();
            column.logicalType = logical == null ? "" : logical.toString();
            column.repetition = file.getSchema().getType(descriptor.getPath()).getRepetition().name();
            column.definitionLevel = descriptor.getMaxDefinitionLevel();
            column.repetitionLevel = descriptor.getMaxRepetitionLevel();
            info.columns.add(column);
        }
    }
}
