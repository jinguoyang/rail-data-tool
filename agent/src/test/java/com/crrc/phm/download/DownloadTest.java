package com.crrc.phm.download;

import org.apache.hadoop.fs.Path;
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
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

import static org.junit.jupiter.api.Assertions.*;

class DownloadTest {
    @TempDir java.nio.file.Path temp;
    private static final long TIME = Instant.parse("2026-11-12T00:00:00Z").toEpochMilli();
    private static final String TOKEN = "admin";

    Settings settings() throws Exception {
        Settings s = new Settings();
        s.jobs = temp.resolve("jobs");
        s.minFreeBytes = 0;
        s.lines.put("suzhou6", new Settings.Line("苏州6号线", temp.resolve("backup").toUri().toString(), "suzhou6"));
        s.hadoop.set("fs.defaultFS", "file:///");
        s.hadoop.set("fs.file.impl", "org.apache.hadoop.fs.RawLocalFileSystem");
        Files.createDirectories(s.jobs);
        return s;
    }

    Query query() {
        Query q = new Query();
        q.line = "suzhou6";
        q.start = "2026-11-12T08:00:00";
        q.end = "2026-11-12T08:00:01";
        q.scanStart = "2026-11-12";
        q.scanEnd = "2026-11-12";
        q.vehicles = Arrays.asList("1", "2");
        return q;
    }

    static byte[] packet(int vehicle, long time, int type, int order) {
        byte[] data = new byte[30];
        ByteBuffer b = ByteBuffer.wrap(data);
        b.put(new byte[]{'H','E','A','D',4,6,(byte)type,(byte)order});
        b.putShort((short)4).putShort((short)vehicle).putInt((int)(time / 1000)).putShort((short)(time % 1000));
        b.putShort((short)999); // Reserved bytes intentionally differ from timestamp millis.
        data[20] = 42;
        return data;
    }

    void parquet(Settings s, String relative, byte[]... packets) throws Exception {
        java.nio.file.Path file = temp.resolve("backup").resolve(relative);
        Files.createDirectories(file.getParent());
        MessageType schema = MessageTypeParser.parseMessageType("message bytes { required binary data; }");
        SimpleGroupFactory factory = new SimpleGroupFactory(schema);
        try (ParquetWriter<Group> out = ExampleParquetWriter.builder(new Path(file.toUri())).withConf(s.hadoop)
                .withType(schema).withCompressionCodec(CompressionCodecName.SNAPPY).build()) {
            for (byte[] p : packets) out.write(factory.newGroup().append("data", Binary.fromConstantByteArray(p)));
        }
    }

    ExportTask task(Settings s) throws Exception {
        ExportTask task = new ExportTask();
        task.id = UUID.randomUUID().toString();
        task.query = query();
        task.state = "RUNNING";
        Files.createDirectories(s.jobs.resolve(task.id));
        return task;
    }

    @Test void maintenanceMarkerBlocksNewWorkAcrossRestart() throws Exception {
        Settings settings = settings();
        java.nio.file.Path marker = temp.resolve(".rail-uninstall-maintenance");
        String operation = "0123456789abcdef0123456789abcdef";
        Files.write(marker, operation.getBytes(StandardCharsets.US_ASCII));
        try (TaskStore store = new TaskStore(settings, marker)) {
            assertThrows(IllegalStateException.class, () -> store.create(query()));
            assertEquals(0L, store.maintenanceStatus(operation).get("busyTasks"));
            assertThrows(IllegalStateException.class, () -> store.maintenanceStatus("wrong"));
        }
        try (TaskStore store = new TaskStore(settings, marker)) {
            assertThrows(IllegalStateException.class, () -> store.create(query()));
            Files.delete(marker);
            assertNotNull(store.create(query()).id);
        }
    }

    @Test void filtersMultiPacketRowsByTheFirstPacket() throws Exception {
        Settings settings = settings();
        byte[] first = packet(3, TIME, 1, 0);
        byte[] second = packet(1, TIME, 1, 0);
        byte[] combined = Arrays.copyOf(first, first.length + second.length);
        System.arraycopy(second, 0, combined, first.length, second.length);
        parquet(settings, "2026-11-12/a.parquet", combined);
        ExportTask export = task(settings);
        new Extractor(settings).run(export, settings.jobs.resolve(export.id), () -> {});
        assertEquals(1, export.rows);
        assertEquals(0, export.matched);
        assertEquals("NO_MATCH", export.state);
    }

    @Test void headerUsesActualFastParseOffsetsAndExclusiveEnd() {
        Header h = Header.parse("suzhou6", packet(17, TIME + 123, 2, 7));
        assertEquals("17", h.vehicle);
        assertEquals(TIME + 123, h.time);
        assertEquals(2, h.type);
        assertEquals(7, h.order);
        Query q = query();
        assertTrue(q.matches(Header.parse("suzhou6", packet(1, TIME, 1, 0))));
        assertFalse(q.matches(Header.parse("suzhou6", packet(1, TIME + 1000, 1, 0))));
        assertFalse(q.matches(Header.parse("suzhou6", packet(3, TIME, 1, 0))));
        q.types = Collections.singletonList(2);
        q.packages = Collections.singletonList(1);
        assertFalse(q.matches(Header.parse("suzhou6", packet(1, TIME, 1, 1))));
        assertFalse(q.matches(Header.parse("suzhou6", packet(1, TIME, 2, 0))));
        assertTrue(q.matches(Header.parse("suzhou6", packet(1, TIME, 2, 1))));
        assertThrows(IllegalArgumentException.class, () -> Header.parse("suzhou6", new byte[30]));
    }

    @Test void shenzhen12HeaderExtractsMillisecondsAndVehicle() {
        byte[] data = new byte[33];
        data[0]=(byte)0xaa; data[1]=(byte)0xab; data[2]=(byte)0xac; data[5]=50;
        System.arraycopy("1201".getBytes(StandardCharsets.US_ASCII),0,data,14,4);
        data[18]=26; data[19]=11; data[20]=12; data[21]=8; data[24]=6; data[25]=33;
        Header h = Header.parse("shenzhen12",data);
        assertEquals("1201",h.vehicle); assertEquals(TIME+633,h.time); assertEquals(50,h.type);
    }

    @Test void mergedAndUnmergedFilesRetainDuplicateTimesAndOriginalBytes() throws Exception {
        Settings s = settings();
        byte[] first = packet(1, TIME + 123, 1, 0);
        byte[] second = first.clone(); second[20] = 43;
        parquet(s,"2026-11-12/line/merge-1.parquet",first,packet(3,TIME,1,0));
        parquet(s,"2026-11-12/line/nested/data-2.parquet",second,packet(2,TIME+1000,1,0));
        parquet(s,"2026-11-12/line/.history-merge/hidden.parquet",first);
        parquet(s,"2026-11-12/line/data-3.parquet.inprogress",first);
        ExportTask t = task(s);
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        assertEquals("SUCCEEDED",t.state); assertEquals(2,t.files); assertEquals(4,t.rows); assertEquals(2,t.matched);
        List<byte[]> exported = new ArrayList<>();
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile())) {
            for(ZipEntry e:Collections.list(zip.entries()))if(e.getName().endsWith(".bin"))exported.add(read(zip.getInputStream(e)));
            assertNotNull(zip.getEntry("index.csv")); assertNotNull(zip.getEntry("sources.json"));
            assertNotNull(zip.getEntry("packets/1/2026-11-12_08-00-00.123_1_0_1.bin"));
            assertNotNull(zip.getEntry("packets/1/2026-11-12_08-00-00.123_1_0_2.bin"));
        }
        assertEquals(2,exported.size());
        assertTrue(exported.stream().anyMatch(p->Arrays.equals(p,first)));
        assertTrue(exported.stream().anyMatch(p->Arrays.equals(p,second)));
        assertEquals(Extractor.sha256(s.jobs.resolve(t.id).resolve("result.zip")),t.sha256);
    }

    @Test void emptyVehicleListExportsAllVehiclesWithinOtherFilters() throws Exception {
        Settings s = settings();
        parquet(s, "2026-11-12/line/data.parquet", packet(1, TIME, 1, 0),
                packet(3, TIME, 1, 0), packet(3, TIME, 2, 0), packet(1, TIME + 6000, 1, 0));
        ExportTask job = task(s);
        job.query.vehicles = Collections.emptyList();
        job.query.types = Collections.singletonList(1);
        job.query.validate(s);
        new Extractor(s).run(job, s.jobs.resolve(job.id), () -> {});
        assertEquals("SUCCEEDED", job.state);
        assertEquals(2, job.matched);
        try (ZipFile zip = new ZipFile(s.jobs.resolve(job.id).resolve("result.zip").toFile())) {
            assertTrue(zip.stream().anyMatch(entry -> entry.getName().startsWith("packets/1/")));
            assertTrue(zip.stream().anyMatch(entry -> entry.getName().startsWith("packets/3/")));
        }
    }

    @Test void parquetExportPreservesBytesAndProvenance() throws Exception {
        Settings s=settings(); byte[] p=packet(1,TIME,1,0);
        parquet(s,"2026-11-12/line/data.parquet",p);
        ExportTask t=task(s); t.query.format="parquet";
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        java.nio.file.Path out=temp.resolve("extracted.parquet");
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile());InputStream in=zip.getInputStream(zip.getEntry("records.parquet"))){Files.copy(in,out);}
        try(ParquetReader<Group> reader=ParquetReader.builder(new GroupReadSupport(),new Path(out.toUri())).withConf(s.hadoop).build()){
            Group g=reader.read();assertArrayEquals(p,g.getBinary("data",0).getBytes());assertEquals(1,g.getLong("source_row",0));
            assertTrue(g.getBinary("source_file",0).toStringUsingUTF8().endsWith("data.parquet"));assertNull(reader.read());
        }
    }

    @Test void configuredHdfsRootSupportsSelectionsOutsideLineDirectory() throws Exception {
        Settings s = settings();
        s.browseRoot = temp.toUri().toString();
        parquet(s, "non-date/archive.parquet", packet(1, TIME, 1, 0));
        ExportTask job = task(s);
        job.query.scanStart = null;
        job.query.scanEnd = null;
        job.query.hdfsPaths = Arrays.asList("backup/non-date", "backup/non-date/archive.parquet");
        job.query.validate(s);
        new Extractor(s).run(job, s.jobs.resolve(job.id), () -> {});
        assertEquals("SUCCEEDED", job.state);
        assertEquals(1, job.files);
        assertEquals(1, job.matched);
        job.query.hdfsPaths = Collections.singletonList("../elsewhere");
        assertThrows(IllegalArgumentException.class, () -> job.query.validate(s));
    }

    @Test void protocolWithoutLineRootRequiresAnExplicitSharedHdfsSelection() throws Exception {
        java.nio.file.Path config = temp.resolve("download.properties");
        Files.write(config, Arrays.asList("lines=hangquick", "hdfs.browse.root=/backup"), StandardCharsets.UTF_8);
        Settings s = Settings.load(config);
        assertNull(s.lines.get("hangquick").root);
        Query q = query();
        q.line = "hangquick";
        assertThrows(IllegalArgumentException.class, () -> q.validate(s));
        q.scanStart = null;
        q.scanEnd = null;
        q.hdfsPaths = Collections.singletonList("custom/data.parquet");
        q.validate(s);
        assertEquals(new Path("/backup"), q.scanRoot(s));
    }

    @Test void configuredAdditionalParserFiltersAndExportsTwoBytePacketNumbers() throws Exception {
        Settings s = settings();
        s.lines.put("suzhou4", new Settings.Line("苏州4号线", s.lines.get("suzhou6").root, "suzhou4"));
        byte[] matching = packet(1, TIME, 1, 0);
        ByteBuffer.wrap(matching).putShort(9, (short) 42).putInt(11, (int) (TIME / 1000))
                .putShort(15, (short) 123).putShort(17, (short) 258);
        byte[] otherOrder = matching.clone();
        ByteBuffer.wrap(otherOrder).putShort(17, (short) 2);
        parquet(s, "2026-11-12/line/data.parquet", matching, otherOrder);
        ExportTask job = task(s);
        job.query.line = "suzhou4";
        job.query.vehicles = Collections.singletonList("42");
        job.query.packages = Collections.singletonList(258);
        job.query.validate(s);
        new Extractor(s).run(job, s.jobs.resolve(job.id), () -> {});
        assertEquals("SUCCEEDED", job.state);
        assertEquals(1, job.matched);
        try (ZipFile zip = new ZipFile(s.jobs.resolve(job.id).resolve("result.zip").toFile())) {
            ZipEntry raw = zip.getEntry("packets/42/2026-11-12_08-00-00.123_1_258_1.bin");
            assertNotNull(raw);
            assertArrayEquals(matching, read(zip.getInputStream(raw)));
        }
    }

    @Test void selectedDirectoriesAndFilesLimitScanAndDeduplicateOverlap() throws Exception {
        Settings s = settings();
        parquet(s, "2026-11-12/line/a.parquet", packet(1, TIME, 1, 0));
        parquet(s, "2026-11-12/line/b.parquet", packet(1, TIME, 1, 1));
        parquet(s, "2026-11-13/other/c.parquet", packet(1, TIME, 1, 2));
        parquet(s, "2026-11-13/other/d.parquet", packet(1, TIME, 1, 3));
        ExportTask task = task(s);
        task.query.scanStart = null;
        task.query.scanEnd = null;
        task.query.paths = Arrays.asList("2026-11-12/line", "2026-11-12/line/a.parquet", "2026-11-13/other/c.parquet");
        task.query.validate(s);
        new Extractor(s).run(task, s.jobs.resolve(task.id), () -> {});
        assertEquals("SUCCEEDED", task.state);
        assertEquals(3, task.files);
        assertEquals(3, task.matched);
        task.query.paths = Collections.singletonList("2026-11-12/../outside");
        assertThrows(IllegalArgumentException.class, () -> task.query.validate(s));
        task.query.paths = Collections.singletonList("2026-11-12/missing.parquet");
        assertThrows(java.io.IOException.class, () -> new Extractor(s).run(task, s.jobs.resolve(task.id), () -> {}));
    }

    @Test void originalParquetDownloadsEverySelectedFileWithoutParsingOrFiltering() throws Exception {
        Settings s=settings();
        parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0),packet(3,TIME+5000,1,0));
        parquet(s,"2026-11-12/other/data.parquet",packet(3,TIME,1,0));
        parquet(s,"2026-11-12/unreadable-header.parquet",new byte[]{0});
        parquet(s,"2026-11-12/empty.parquet");
        ExportTask t=task(s);t.query.format="source";
        t.query.start="invalid";t.query.end=null;
        t.query.types=Collections.singletonList(-1);t.query.expectedProtocol="outdated";
        t.query.scanStart=t.query.scanEnd=null;
        t.query.hdfsPaths=Arrays.asList("2026-11-12", "2026-11-12/other/data.parquet");
        t.query.validate(s);
        assertEquals("",t.query.start);assertEquals("",t.query.end);
        assertTrue(t.query.vehicles.isEmpty());assertTrue(t.query.types.isEmpty());assertNull(t.query.expectedProtocol);
        s.maxPackets=0; // Whole-file downloads do not count or inspect packet rows.
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        assertEquals("SUCCEEDED",t.state);assertTrue(t.downloadable());
        assertEquals(4,t.files);assertEquals(4,t.completedFiles);
        assertEquals(0,t.matched);assertEquals(0,t.rows);assertEquals(0,t.badRows);assertNull(t.details.scan);
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile())){
            assertEquals(4,Collections.list(zip.entries()).stream().filter(e->e.getName().endsWith(".parquet")).count());
            Extractor.Source[] sources=Extractor.JSON.readValue(zip.getInputStream(zip.getEntry("sources.json")),Extractor.Source[].class);
            for(Extractor.Source source:sources){
                byte[] bytes=read(zip.getInputStream(zip.getEntry(source.entry)));
                assertArrayEquals(Files.readAllBytes(java.nio.file.Paths.get(java.net.URI.create(source.path))),bytes);
                assertEquals(source.sha256,Extractor.hex(Extractor.digest().digest(bytes)));
            }
            assertTrue(Extractor.JSON.readTree(zip.getInputStream(zip.getEntry("manifest.json"))).get("scope").asText().contains("不解析报文"));
        }
        SamplePreview preview=SamplePreview.read(s,t.query);
        assertEquals(0,preview.matched);
        assertFalse(preview.fileMetadata.isEmpty());
        assertTrue(preview.records.stream().allMatch(r -> "UNFILTERED".equals(r.filter) || "INVALID".equals(r.filter)));
    }

    @Test void originalDownloadStillValidatesPathsAndProtocolMetadata() throws Exception {
        Settings s=settings();Query q=query();q.format="source";
        q.paths=Collections.singletonList("../outside");
        assertThrows(IllegalArgumentException.class,()->q.validate(s));
        q.paths=Collections.singletonList("2026-11-12");q.analysisProtocol="bad";
        assertThrows(IllegalArgumentException.class,()->q.validate(s));
    }

    @Test void originalDownloadApiWorksWithoutTimesAndSurvivesRestart() throws Exception {
        Settings s=settings();s.port=0;
        parquet(s,"2026-11-12/a.parquet",new byte[]{0});
        String id;
        try(DownloadServer server=new DownloadServer(s,TOKEN,null)){
            server.start();String base="http://127.0.0.1:"+server.port();
            HttpURLConnection config=request(base+"/api/config",null,null);
            assertTrue(Extractor.JSON.readTree(config.getInputStream()).get("directSourceDownload").asBoolean());config.disconnect();
            Query q=new Query();q.line="suzhou6";q.format="source";q.hdfsPaths=Collections.singletonList("2026-11-12/a.parquet");
            HttpURLConnection created=request(base+"/api/tasks",Extractor.JSON.writeValueAsString(q),null);
            assertEquals(202,created.getResponseCode());id=Extractor.JSON.readTree(created.getInputStream()).get("id").asText();created.disconnect();
            String state="";long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(15);
            while(System.nanoTime()<deadline){
                HttpURLConnection poll=request(base+"/api/tasks/"+id,null,null);
                state=Extractor.JSON.readTree(poll.getInputStream()).get("state").asText();poll.disconnect();
                if(state.equals("SUCCEEDED")||state.equals("FAILED"))break;
                Thread.sleep(20);
            }
            assertEquals("SUCCEEDED",state);
            HttpURLConnection download=request(base+"/api/tasks/"+id+"/download",null,null);
            assertEquals(200,download.getResponseCode());assertTrue(read(download.getInputStream()).length>0);download.disconnect();
        }
        try(TaskStore store=new TaskStore(s)){
            assertTrue(store.get(id).downloadable());assertEquals(0,store.get(id).matched);
        }
    }

    ExportTask retained(Settings s, int ageDays, int size) throws Exception {
        ExportTask t=task(s);t.state="SUCCEEDED";t.matched=1;
        t.created=Instant.now().minusSeconds(ageDays*86400L+10).toString();t.finished=t.created;
        Files.write(s.jobs.resolve(t.id).resolve("result.zip"),new byte[size]);
        Extractor.JSON.writeValue(s.jobs.resolve(t.id).resolve("task.json").toFile(),t);
        return t;
    }

    @Test void retentionExpiresOldResultsButPreservesTaskHistoryAndUnrelatedFiles() throws Exception {
        Settings s=settings();ExportTask old=retained(s,4,2000);ExportTask fresh=retained(s,0,2000);
        Files.write(s.jobs.resolve("unrelated.txt"),new byte[]{1});
        try(TaskStore store=new TaskStore(s)){
            assertEquals("EXPIRED",store.get(old.id).state);
            assertFalse(Files.exists(s.jobs.resolve(old.id).resolve("result.zip")));
            assertTrue(Files.exists(s.jobs.resolve(old.id).resolve("task.json")));
            assertEquals("SUCCEEDED",store.get(fresh.id).state);
            assertTrue(Files.exists(s.jobs.resolve("unrelated.txt")));
        }
    }

    @Test void capacityEvictsOldestCompletedResultFirst() throws Exception {
        Settings s=settings();ExportTask old=retained(s,1,200000);ExportTask fresh=retained(s,0,2000);
        s.retentionBytes=150000;
        try(TaskStore store=new TaskStore(s)){
            assertEquals("EXPIRED",store.get(old.id).state);
            assertEquals("SUCCEEDED",store.get(fresh.id).state);
        }
    }

    @Test void downloadingResultIsProtectedFromAutomaticCleanup() throws Exception {
        Settings s=settings();ExportTask saved=retained(s,0,200000);
        try(TaskStore store=new TaskStore(s)){
            ExportTask t=store.get(saved.id);store.beginDownload(t);
            s.retentionBytes=150000;
            assertThrows(java.io.IOException.class,store::maintain);
            assertTrue(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
            store.endDownload(t);store.maintain();
            assertEquals("EXPIRED",t.state);
        }
    }

    @Test void directoryBrowserIsConfinedToConfiguredBackupRoot() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0));
        assertEquals("2026-11-12/line",DirectoryBrowser.list(s,"suzhou6","2026-11-12/line").get("path"));
        assertEquals(1,((List<?>)DirectoryBrowser.list(s,"suzhou6","").get("entries")).size());
        for(String invalid:Arrays.asList("../outside","/etc","2026-11-12/../other","file:/etc","2026-11-12//line")){
            assertThrows(IllegalArgumentException.class,()->DirectoryBrowser.list(s,"suzhou6",invalid));
        }
        assertThrows(IllegalArgumentException.class,()->DirectoryBrowser.list(s,"unknown",""));
        s.browseRoot=temp.toUri().toString();
        assertEquals("backup/2026-11-12/line",DirectoryBrowser.list(s,"suzhou6","backup/2026-11-12/line").get("path"));
        assertEquals(new Path(temp.toUri()).toString().replaceAll("/$", ""),DirectoryBrowser.list(s,"suzhou6","").get("root").toString().replaceAll("/$", ""));
        assertEquals(temp.resolve("backup").toUri().toString().replaceAll("/$", ""),s.lines.get("suzhou6").root.replaceAll("/$", ""));
    }

    @Test void zip64SupportsMoreThan65535RecordsWithoutDroppingDuplicates() throws Exception {
        Settings s=settings();
        byte[][] packets=new byte[66000][];
        Arrays.fill(packets,packet(1,TIME,1,0));
        parquet(s,"2026-11-12/line/data.parquet",packets);
        ExportTask t=task(s);
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        assertEquals("SUCCEEDED",t.state);
        assertEquals(66000,t.matched);
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile())){
            assertEquals(66004,zip.size());
            assertArrayEquals(packets[0],read(zip.getInputStream(zip.getEntry("packets/1/2026-11-12_08-00-00.000_1_0_66000.bin"))));
        }
    }

    @Test void badRowsDoNotBlockGoodRowsAndMissingDatesRemainVisible() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",new byte[2],packet(1,TIME,1,0));
        ExportTask t=task(s);t.query.scanEnd="2026-11-13";
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        assertEquals("PARTIAL",t.state);assertEquals(1,t.matched);assertEquals(1,t.badRows);
        assertEquals(Collections.singletonList("2026-11-13"),t.missingDates);
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile())){
            String errors=new String(read(zip.getInputStream(zip.getEntry("errors.csv"))),StandardCharsets.UTF_8);
            assertTrue(errors.contains("data.parquet"));
        }
    }

    @Test void lateArrivalCanBeFoundInExplicitLaterBackupDate() throws Exception {
        Settings s=settings();parquet(s,"2026-11-14/line/data.parquet",packet(1,TIME,1,0));
        ExportTask t=task(s);t.query.scanStart="2026-11-14";t.query.scanEnd="2026-11-14";
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});assertEquals(1,t.matched);
    }

    @Test void sourceChangeIsFailureNotSuccess() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0));
        ExportTask t=task(s);
        assertThrows(java.io.IOException.class,()->new Extractor(s).run(t,s.jobs.resolve(t.id),()->{
            if(t.completedFiles==1)Files.write(temp.resolve("backup/2026-11-12/line/new.parquet"),new byte[]{1});
        }));
        assertFalse(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
    }

    @Test void corruptedParquetAndLimitsCannotPublishSuccess() throws Exception {
        Settings s=settings();Files.createDirectories(temp.resolve("backup/2026-11-12/line"));
        Files.write(temp.resolve("backup/2026-11-12/line/broken.parquet"),new byte[]{1,2,3});
        ExportTask t=task(s);
        assertThrows(Exception.class,()->new Extractor(s).run(t,s.jobs.resolve(t.id),()->{}));
        assertFalse(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
        s.maxInputBytes=1;ExportTask u=task(s);
        assertThrows(java.io.IOException.class,()->new Extractor(s).run(u,s.jobs.resolve(u.id),()->{}));
    }

    @Test void cancellationAndDiskReserveAreEnforced() throws Exception {
        Settings s=settings();ExportTask t=task(s);t.cancelRequested=true;
        assertThrows(CancellationException.class,()->new Extractor(s).run(t,s.jobs.resolve(t.id),()->{}));
        t.cancelRequested=false;s.minFreeBytes=Long.MAX_VALUE;
        assertThrows(java.io.IOException.class,()->new Extractor(s).run(t,s.jobs.resolve(t.id),()->{}));
    }

    @Test void outputAndPacketLimitsFailWithoutDownload() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0),packet(1,TIME,1,0));
        s.maxPackets=1;ExportTask t=task(s);
        assertThrows(java.io.IOException.class,()->new Extractor(s).run(t,s.jobs.resolve(t.id),()->{}));
        assertFalse(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
        s.maxPackets=100;s.maxOutputBytes=10;ExportTask u=task(s);
        assertThrows(java.io.IOException.class,()->new Extractor(s).run(u,s.jobs.resolve(u.id),()->{}));
        assertFalse(Files.exists(s.jobs.resolve(u.id).resolve("result.zip")));
    }

    @Test void restartCompletedResultPreservesDownload() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0));
        String id;
        try(TaskStore store=new TaskStore(s)){
            ExportTask t=store.create(query());id=t.id;
            long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(15);
            while(!t.downloadable() && !t.state.equals("FAILED") && System.nanoTime()<deadline)Thread.sleep(20);
            assertEquals("SUCCEEDED",t.state,t.message);
        }
        try(TaskStore store=new TaskStore(s)){
            assertEquals("SUCCEEDED",store.get(id).state);
            assertTrue(Files.isRegularFile(store.directory(store.get(id)).resolve("result.zip")));
            assertFalse(Files.exists(store.directory(store.get(id)).resolve("result.zip.part")));
        }
    }

    @Test void invalidFiltersAreRejected() throws Exception {
        Settings s=settings();Query q=query();q.validate(s);
        q.scanStart="../../etc";Query invalidDate=q;assertThrows(RuntimeException.class,()->invalidDate.validate(s));
        q=query();q.end=q.start;Query same=q;assertThrows(IllegalArgumentException.class,()->same.validate(s));
        q=query();q.vehicles=Collections.singletonList("../../etc");Query traversal=q;assertThrows(IllegalArgumentException.class,()->traversal.validate(s));
    }

    @Test void restartMarksUnfinishedTaskAndPreservesConditions() throws Exception {
        Settings s=settings();ExportTask t=task(s);t.created=Instant.now().toString();
        Extractor.JSON.writeValue(s.jobs.resolve(t.id).resolve("task.json").toFile(),t);
        Files.write(s.jobs.resolve(t.id).resolve("result.zip.part"),new byte[]{1});
        try(TaskStore store=new TaskStore(s)){
            assertEquals("INTERRUPTED",store.get(t.id).state);
            assertEquals(t.query.start,store.get(t.id).query.start);
            assertFalse(Files.exists(s.jobs.resolve(t.id).resolve("result.zip.part")));
        }
    }

    @Test void onlyOneServiceMayOwnJobsDirectory() throws Exception {
        Settings s=settings();
        try(TaskStore first=new TaskStore(s)){
            assertThrows(java.io.IOException.class,()->new TaskStore(s));
        }
        try(TaskStore reopened=new TaskStore(s)){
            assertTrue(reopened.list().isEmpty());
        }
    }

    @Test void sqliteIsAuthoritativeAfterImportingLegacyJson() throws Exception {
        Settings s=settings();ExportTask saved=retained(s,0,2000);
        try(TaskStore store=new TaskStore(s)){assertEquals("SUCCEEDED",store.get(saved.id).state);}
        Files.write(s.jobs.resolve(saved.id).resolve("task.json"),"invalid stale json".getBytes(StandardCharsets.UTF_8));
        try(TaskStore store=new TaskStore(s)){
            assertEquals("SUCCEEDED",store.get(saved.id).state);
        }
        assertTrue(Files.size(s.jobs.resolve("tasks.sqlite"))>0);
    }

    @Test void incompleteCleanupContinuesAfterRestart() throws Exception {
        Settings s=settings();ExportTask saved=retained(s,0,2000);saved.state="EXPIRING";
        Extractor.JSON.writeValue(s.jobs.resolve(saved.id).resolve("task.json").toFile(),saved);
        try(TaskStore store=new TaskStore(s)){
            assertEquals("EXPIRED",store.get(saved.id).state);
            assertFalse(Files.exists(s.jobs.resolve(saved.id).resolve("result.zip")));
        }
    }

    @Test void expiredHistoryIsRetainedWhenHistoryLimitIsReached() throws Exception {
        Settings s=settings();s.maxJobs=1;ExportTask old=retained(s,4,2000);
        try(TaskStore store=new TaskStore(s)){
            assertThrows(IllegalStateException.class,()->store.create(query()));
            assertEquals("EXPIRED",store.get(old.id).state);
            assertTrue(Files.isDirectory(s.jobs.resolve(old.id)));
        }
        try(TaskStore store=new TaskStore(s)){
            assertEquals("EXPIRED",store.get(old.id).state);
        }
    }

    @Test void manualResultAndOldTaskCleanupHaveDistinctEffectsAndProtectDownloads() throws Exception {
        Settings s=settings();s.retentionDays=90;
        ExportTask old=retained(s,31,2000), pinned=retained(s,35,3000), fresh=retained(s,1,500), expired=retained(s,95,7000);
        try(TaskStore store=new TaskStore(s)){
            store.beginDownload(store.get(pinned.id));
            TaskStore.ResultInventory before=store.results();
            assertEquals(3,before.items.size());assertEquals(5500,before.bytes);
            assertEquals(2,store.oldTasks(false).eligible);assertEquals(1,store.oldTasks(false).inUse);
            assertThrows(IllegalStateException.class,()->store.deleteResult(pinned.id));
            assertEquals(2,store.oldTasks(true).removed);
            assertThrows(IllegalArgumentException.class,()->store.get(old.id));
            assertThrows(IllegalArgumentException.class,()->store.get(expired.id));
            assertFalse(Files.exists(s.jobs.resolve(old.id)));
            assertEquals("SUCCEEDED",store.get(pinned.id).state);
            store.endDownload(store.get(pinned.id));
            store.deleteResult(fresh.id);
            assertEquals("EXPIRED",store.get(fresh.id).state);
            assertEquals(2,store.list().size());
        }
        try(TaskStore store=new TaskStore(s)){
            assertTrue(store.get(fresh.id).message.startsWith("结果已手动删除"));
            assertEquals(1,store.results().items.size());
        }
    }

    @Test void administratorSessionAndConfirmationRequiredToDeleteResults() throws Exception {
        Settings s=settings();s.port=0;
        java.nio.file.Path properties=temp.resolve("admin.properties");
        Files.write(properties, Arrays.asList("lines=suzhou6","hdfs.browse.root=/backup"),StandardCharsets.UTF_8);
        ExportTask task=retained(s,0,2000), old=retained(s,35,7000);
        try(DownloadServer app=new DownloadServer(s,TOKEN,properties)){
            app.start();
            String base="http://127.0.0.1:"+app.port();
            String result=base+"/api/system/results";
            HttpURLConnection denied=request(result,null,null);
            assertEquals(403,denied.getResponseCode());denied.disconnect();
            HttpURLConnection disk=request(base+"/api/disk",null,null);
            assertTrue(Extractor.JSON.readTree(read(disk.getInputStream())).get("usable").asLong()>0);disk.disconnect();
            HttpURLConnection admin=request(base+"/api/system/login","{\"token\":\""+TOKEN+"\"}",null);
            assertEquals(200,admin.getResponseCode());
            String both=admin.getHeaderField("Set-Cookie").split(";")[0];admin.disconnect();
            HttpURLConnection list=request(result,null,both);
            assertEquals(2000,Extractor.JSON.readTree(read(list.getInputStream())).get("bytes").asLong());list.disconnect();
            String delete=result+"/"+task.id+"/delete";
            HttpURLConnection unconfirmed=request(delete,"{}",both);
            assertEquals(400,unconfirmed.getResponseCode());unconfirmed.disconnect();
            HttpURLConnection confirmed=request(delete,"{\"confirmation\":\"delete-result\"}",both);
            assertEquals(200,confirmed.getResponseCode());confirmed.disconnect();
            HttpURLConnection history=request(base+"/api/tasks/"+task.id,null,null);
            assertEquals("EXPIRED",Extractor.JSON.readTree(read(history.getInputStream())).get("state").asText());history.disconnect();
            String cleanup=base+"/api/system/tasks/older-than-30-days";
            HttpURLConnection plan=request(cleanup,null,both);
            assertEquals(1,Extractor.JSON.readTree(read(plan.getInputStream())).get("eligible").asInt());plan.disconnect();
            HttpURLConnection unconfirmedBulk=request(cleanup,"{}",both);
            assertEquals(400,unconfirmedBulk.getResponseCode());unconfirmedBulk.disconnect();
            HttpURLConnection confirmedBulk=request(cleanup,"{\"confirmation\":\"delete-old-tasks\"}",both);
            assertEquals(1,Extractor.JSON.readTree(read(confirmedBulk.getInputStream())).get("removed").asInt());confirmedBulk.disconnect();
            assertFalse(Files.exists(s.jobs.resolve(old.id)));
        }
    }

    @Test void percentAndByteWarningsAreIndependentOfTheHardReserve() {
        Settings s = new Settings();
        s.minFreeBytes = 5_000_000_000L;
        s.warningFreePercent = 15;
        s.warningFreeBytes = 20_000_000_000L;
        TaskStore.DiskSpace percentOnly = TaskStore.diskSpace(s, 200_000_000_000L, 25_000_000_000L);
        assertTrue(percentOnly.warning.contains("15%"));
        assertFalse(percentOnly.blocked);
        TaskStore.DiskSpace bytesOnly = TaskStore.diskSpace(s, 100_000_000_000L, 18_000_000_000L);
        assertTrue(bytesOnly.warning.contains("20 GB"));
        assertFalse(bytesOnly.blocked);
        s.warningFreePercent = 0;
        s.warningFreeBytes = 0;
        assertNull(TaskStore.diskSpace(s, 100_000_000_000L, 10_000_000_000L).warning);
        assertTrue(TaskStore.diskSpace(s, 100_000_000_000L, 4_000_000_000L).blocked);
    }

    @Test void runningExportStopsBeforePublishingWhenDiskReserveIsCrossed() throws Exception {
        Settings s = settings();
        parquet(s, "2026-11-12/line/export.parquet", packet(1, TIME, 1, 0));
        ExportTask task = task(s);
        java.nio.file.Path output = s.jobs.resolve(task.id);
        Extractor extractor = new Extractor(s);
        assertThrows(Extractor.InsufficientSpace.class, () ->
                extractor.run(task, output, () -> s.minFreeBytes = Long.MAX_VALUE));
        assertFalse(Files.exists(output.resolve("result.zip")));
    }

    @Test void corruptedDatabaseFailsExplicitlyWithoutReplacingHistory() throws Exception {
        Settings s=settings();byte[] damaged="not a sqlite database".getBytes(StandardCharsets.UTF_8);
        Files.write(s.jobs.resolve("tasks.sqlite"),damaged);
        assertThrows(java.io.IOException.class,()->new TaskStore(s));
        assertArrayEquals(damaged,Files.readAllBytes(s.jobs.resolve("tasks.sqlite")));
    }

    @Test void zeroMatchesNeverPublishDownloadForFilteredFormats() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/line/data.parquet",packet(3,TIME,1,0));
        for(String mode:Arrays.asList("raw","parquet")){
            ExportTask t=task(s);t.query.format=mode;
            new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
            assertEquals("NO_MATCH",t.state);assertFalse(t.downloadable());
            assertEquals(1, t.details.scan.otherVehicle);
            assertTrue(t.message.contains("所选时间内没有匹配的车辆"));
            assertFalse(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
        }
        ExportTask legacy=task(s);legacy.state="SUCCEEDED";
        assertFalse(legacy.downloadable());
    }

    @Test void previewSharesFiltersAndOnlyReadsABoundedSample() throws Exception {
        Settings s = settings();
        byte[][] packets = new byte[20][];
        Arrays.fill(packets, packet(1, TIME + 5, 2, 3));
        packets[0] = new byte[0];
        packets[1] = packet(1, TIME - 1, 2, 3);
        packets[2] = packet(9, TIME, 2, 3);
        packets[3] = packet(1, TIME, 1, 3);
        packets[4] = packet(1, TIME, 2, 4);
        for (int i = 0; i < 5; i++) parquet(s, "2026-11-12/" + i + ".parquet", packets);
        Query q = query();
        q.types = Collections.singletonList(2);
        q.packages = Collections.singletonList(3);
        SamplePreview sample = SamplePreview.read(s, q);
        assertEquals(5, sample.files);
        assertEquals(1, sample.sampledFiles.size());
        assertEquals(3, sample.fileMetadata.size());
        assertEquals(20, sample.rows);
        assertEquals(20, sample.records.size());
        assertEquals(1, sample.badRows);
        assertEquals(15, sample.matched);
        assertEquals(1, sample.scan.outsideTime);
        assertEquals(1, sample.scan.otherVehicle);
        assertEquals(1, sample.scan.otherType);
        assertEquals(1, sample.scan.otherPackage);
        assertEquals("INVALID", sample.records.get(0).filter);
        assertEquals(1, sample.records.get(0).row);
        assertNull(sample.records.get(0).time);
        assertEquals("TIME", sample.records.get(1).filter);
        assertEquals(TIME - 1, sample.records.get(1).time);
        assertTrue(sample.truncated);
        assertEquals(Long.valueOf(20), sample.fileMetadata.get(0).rows);
        assertEquals(20, sample.fileMetadata.get(0).sampledRows);
        assertEquals(0, sample.fileMetadata.get(1).sampledRows);
        assertEquals(1, sample.fileMetadata.get(0).rowGroups.size());
        assertEquals("data", sample.fileMetadata.get(0).columns.get(0).name);
        assertEquals("BINARY", sample.fileMetadata.get(0).columns.get(0).physicalType);
        assertEquals(Collections.singletonList("SNAPPY"), sample.fileMetadata.get(0).compression);
        assertTrue(sample.fileMetadata.get(1).source.endsWith("/1.parquet"));
        assertTrue(sample.fileMetadata.get(2).source.endsWith("/2.parquet"));
        assertTrue(sample.issues.isEmpty());
        try (java.util.stream.Stream<java.nio.file.Path> results = Files.list(s.jobs)) {
            assertEquals(0, results.count());
        }
    }

    @Test void previewLimitSpansFilesAndKeepsPhysicalSourceRows() throws Exception {
        Settings s=settings();
        parquet(s,"2026-11-12/a.parquet",packet(1,TIME,1,0),packet(1,TIME,1,1));
        byte[][] packets=new byte[100][];
        Arrays.fill(packets,Arrays.copyOf(packet(1,TIME,1,0),300));
        packets[18]=new byte[0]; // This row must never be read: 2 + 18 rows already use the budget.
        parquet(s,"2026-11-12/b.parquet",packets);
        parquet(s,"2026-11-12/c.parquet",new byte[0]);
        SamplePreview sample=SamplePreview.read(s,query());
        assertEquals(20,sample.rows);assertEquals(20,sample.records.size());assertEquals(0,sample.badRows);
        assertEquals(2,sample.sampledFiles.size());assertEquals(3,sample.fileMetadata.size());
        assertTrue(sample.records.get(0).source.endsWith("a.parquet"));
        assertEquals(1,sample.records.get(2).row);assertEquals(18,sample.records.get(19).row);
        assertTrue(sample.records.get(19).source.endsWith("b.parquet"));
        assertEquals(300,sample.records.get(2).bytes);assertTrue(sample.records.get(2).dataTruncated);
        assertEquals(256,sample.records.get(2).dataPreview.length());
        assertEquals(Long.valueOf(100),sample.fileMetadata.get(1).rows);
        assertEquals(18,sample.fileMetadata.get(1).sampledRows);
        assertEquals(0,sample.fileMetadata.get(2).sampledRows);
    }

    @Test void previewEmptyAndUnreadableFilesStillReturnMetadataAndReasons() throws Exception {
        Settings s=settings();
        parquet(s,"2026-11-12/a.parquet");
        Files.write(temp.resolve("backup/2026-11-12/b.parquet"),new byte[]{1,2});
        SamplePreview sample=SamplePreview.read(s,query());
        assertEquals(0,sample.rows);assertTrue(sample.records.isEmpty());
        assertEquals(2,sample.fileMetadata.size());
        assertEquals(Long.valueOf(0),sample.fileMetadata.get(0).rows);
        assertEquals(1,sample.fileMetadata.get(0).columns.size());
        assertTrue(sample.fileMetadata.get(0).note.contains("空文件"));
        assertNull(sample.fileMetadata.get(1).rows);assertEquals(1,sample.issues.size());
    }

    @Test void previewApiReturnsTwentyRowsAndFooterMetadataWithoutCreatingATask() throws Exception {
        Settings s=settings();s.port=0;
        byte[][] packets=new byte[50][];Arrays.fill(packets,packet(1,TIME,1,0));
        parquet(s,"2026-11-12/a.parquet",packets);
        try(DownloadServer server=new DownloadServer(s,TOKEN,null)){
            server.start();String base="http://127.0.0.1:"+server.port();
            HttpURLConnection response=request(base+"/api/files/sample",Extractor.JSON.writeValueAsString(query()),null);
            assertEquals(200,response.getResponseCode());
            com.fasterxml.jackson.databind.JsonNode result=Extractor.JSON.readTree(response.getInputStream());response.disconnect();
            assertEquals(20,result.path("rows").asInt());assertEquals(20,result.path("records").size());
            assertEquals(20,result.path("rowLimit").asInt());
            assertEquals(50,result.path("fileMetadata").get(0).path("rows").asInt());
            assertEquals("BINARY",result.path("fileMetadata").get(0).path("columns").get(0).path("physicalType").asText());
            HttpURLConnection tasks=request(base+"/api/tasks",null,null);
            assertEquals(0,Extractor.JSON.readTree(tasks.getInputStream()).size());tasks.disconnect();
        }
    }

    @Test void taskProtocolDetailsSurviveDatabaseRestartAndMatchZipManifest() throws Exception {
        Settings s = settings();
        parquet(s, "2026-11-12/0.parquet", packet(1, TIME, 2, 3));
        ExportTask t = task(s);
        t.created = Instant.now().toString();
        java.nio.file.Path dir = s.jobs.resolve(t.id);
        new Extractor(s).run(t, dir, () -> {});
        String fingerprint = t.details.protocol.sha256;
        try (ZipFile zip = new ZipFile(dir.resolve("result.zip").toFile());
             InputStream in = zip.getInputStream(zip.getEntry("manifest.json"))) {
            assertEquals(fingerprint, Extractor.JSON.readTree(in).path("details").path("protocol").path("sha256").asText());
        }
        java.nio.file.Path db = s.jobs.resolve("tasks.sqlite");
        try (TaskDatabase database = new TaskDatabase(db)) {
            database.save(t);
        }
        try (TaskDatabase database = new TaskDatabase(db)) {
            ExportTask restored = database.load().get(0);
            assertEquals(fingerprint, restored.details.protocol.sha256);
            assertEquals(t.details.sourcePreview, restored.details.sourcePreview);
            assertEquals(Long.valueOf(TIME), restored.details.scan.earliest);
            assertFalse(Extractor.JSON.writerWithView(ExportTask.class).writeValueAsString(restored).contains("\"details\""));
        }
        try (java.sql.Connection previous = java.sql.DriverManager.getConnection("jdbc:sqlite:" + db);
             java.sql.Statement statement = previous.createStatement();
             java.sql.ResultSet result = statement.executeQuery("SELECT payload FROM tasks")) {
            assertTrue(result.next());
            assertFalse(Extractor.JSON.readTree(result.getString(1)).has("details"));
        }
    }

    @Test void zipNamesHaveDistinctTypePrefixes() throws Exception {
        Settings s=settings();ExportTask t=task(s);
        t.query.format="raw";assertTrue(t.downloadName().startsWith("raw-bin-suzhou6-"));
        t.query.format="parquet";assertTrue(t.downloadName().startsWith("filtered-parquet-suzhou6-"));
        t.query.format="source";assertTrue(t.downloadName().startsWith("original-parquet-suzhou6-"));
        assertTrue(t.downloadName().endsWith(".zip"));
    }

    @Test void manualDeleteRemovesZipAndHistoryButProtectsDownloadAndForeignFiles() throws Exception {
        Settings s=settings();ExportTask saved=retained(s,0,2000);
        try(TaskStore store=new TaskStore(s)){
            ExportTask t=store.get(saved.id);store.beginDownload(t);
            assertThrows(IllegalStateException.class,()->store.delete(t.id));
            store.endDownload(t);
            Files.write(s.jobs.resolve(t.id).resolve("foreign.txt"),new byte[]{1});
            assertThrows(java.io.IOException.class,()->store.delete(t.id));
            assertTrue(Files.exists(s.jobs.resolve(t.id).resolve("result.zip")));
            Files.delete(s.jobs.resolve(t.id).resolve("foreign.txt"));
            store.delete(t.id);assertFalse(Files.exists(s.jobs.resolve(t.id)));
            assertThrows(IllegalArgumentException.class,()->store.get(t.id));
        }
        try(TaskStore store=new TaskStore(s)){assertTrue(store.list().isEmpty());}
    }

    @Test void deletionInterruptedByRestartIsCompleted() throws Exception {
        Settings s=settings();ExportTask saved=retained(s,0,2000);
        try(TaskStore store=new TaskStore(s)){assertNotNull(store.get(saved.id));}
        saved.state="DELETING";
        try(TaskDatabase db=new TaskDatabase(s.jobs.resolve("tasks.sqlite"))){db.save(saved);}
        try(TaskStore store=new TaskStore(s)){
            assertTrue(store.list().isEmpty());assertFalse(Files.exists(s.jobs.resolve(saved.id)));
        }
    }

    @Test void paginationAndTaskFiltersAreAppliedBeforePaging() throws Exception {
        Settings s=settings();retained(s,0,20);ExportTask target=retained(s,1,20);retained(s,2,20);
        target.query.format="source";target.query.vehicles=Collections.singletonList("77");
        target.message="导出磁盘空间不足";
        Extractor.JSON.writeValue(s.jobs.resolve(target.id).resolve("task.json").toFile(),target);
        try(TaskStore store=new TaskStore(s)){
            java.util.Map<String,String> q=new java.util.HashMap<>();q.put("pageSize","2");q.put("page","1");
            TaskStore.MapPage page=store.page(q);assertEquals(3,page.total);assertEquals(2,page.items.size());assertEquals(2,page.pages);
            q.put("page","2");assertEquals(1,store.page(q).items.size());
            q.put("q","77");q.put("format","source");q.put("state","SUCCEEDED");q.put("line","suzhou6");
            page=store.page(q);assertEquals(1,page.total);assertEquals(1,page.page);assertEquals(target.id,page.items.get(0).id);
            q.put("q","磁盘空间不足"); assertEquals(1,store.page(q).total);
            q.put("state","FAILED");assertEquals(0,store.page(q).total);
            q.put("page","-1");assertThrows(IllegalArgumentException.class,()->store.page(q));
        }
    }

    @Test void anonymousTaskLifecycleAndRangeDownloadWithAdministratorOnlyDeletion() throws Exception {
        Settings s=settings();s.port=0;parquet(s,"2026-11-12/line/data.parquet",packet(1,TIME,1,0));
        try(DownloadServer app=new DownloadServer(s,TOKEN,null)){
            app.start();String base="http://127.0.0.1:"+app.port();
            HttpURLConnection config=request(base+"/api/config",null,null);
            assertEquals(200,config.getResponseCode());read(config.getInputStream());config.disconnect();
            String cookie=null;
            Query partial = query();
            partial.start = partial.end = null;
            HttpURLConnection preview = request(base + "/api/files/sample", Extractor.JSON.writeValueAsString(partial), cookie);
            assertEquals(200, preview.getResponseCode());
            com.fasterxml.jackson.databind.JsonNode sample = Extractor.JSON.readTree(read(preview.getInputStream()));
            assertEquals(1, sample.path("matched").asInt());
            assertEquals(TIME, sample.path("records").get(0).path("time").asLong());
            preview.disconnect();
            HttpURLConnection create=request(base+"/api/tasks",Extractor.JSON.writeValueAsString(partial),cookie);
            assertEquals(202,create.getResponseCode());ExportTask t=Extractor.JSON.readValue(read(create.getInputStream()),ExportTask.class);create.disconnect();
            long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(20);
            do{
                HttpURLConnection status=request(base+"/api/tasks/"+t.id,null,cookie);
                t=Extractor.JSON.readValue(read(status.getInputStream()),ExportTask.class);status.disconnect();
                if(!t.state.equals("RUNNING")&&!t.state.equals("QUEUED"))break;
                Thread.sleep(30);
            }while(System.nanoTime()<deadline);
            assertEquals("SUCCEEDED",t.state,t.message);
            assertEquals(s.lines.get("suzhou6").protocol.sha256, t.details.protocol.sha256);
            HttpURLConnection download=request(base+"/api/tasks/"+t.id+"/download",null,cookie);
            download.setRequestProperty("Range","bytes=0-15");assertEquals(206,download.getResponseCode());
            assertEquals(16,read(download.getInputStream()).length);assertTrue(download.getHeaderField("Content-Range").startsWith("bytes 0-15/"));download.disconnect();
            HttpURLConnection invalid=request(base+"/api/tasks/"+t.id+"/download",null,cookie);
            invalid.setRequestProperty("Range","bytes=999999999-");assertEquals(416,invalid.getResponseCode());invalid.disconnect();
            HttpURLConnection full=request(base+"/api/tasks/"+t.id+"/download",null,cookie);
            full.setRequestProperty("Range","bytes=0-15");full.setRequestProperty("If-Range","\"old-result\"");
            assertEquals(200,full.getResponseCode());byte[] zipBytes=read(full.getInputStream());
            assertEquals(t.sha256,Extractor.hex(Extractor.digest().digest(zipBytes)));full.disconnect();
            HttpURLConnection head=request(base+"/api/tasks/"+t.id+"/download",null,cookie);
            head.setRequestMethod("HEAD");assertEquals(200,head.getResponseCode());
            assertEquals(Long.toString(zipBytes.length),head.getHeaderField("Content-Length"));
            assertTrue(head.getHeaderField("Content-Disposition").contains("raw-bin-suzhou6-"));head.disconnect();
            HttpURLConnection paged=request(base+"/api/tasks?page=1&pageSize=1&state=SUCCEEDED&format=raw",null,cookie);
            assertEquals(200,paged.getResponseCode());
            com.fasterxml.jackson.databind.JsonNode result=Extractor.JSON.readTree(read(paged.getInputStream()));
            assertEquals(1,result.get("total").asInt());assertEquals(t.id,result.get("items").get(0).get("id").asText());paged.disconnect();
            assertFalse(result.path("items").get(0).has("details"));
            assertEquals(t.sha256, result.path("items").get(0).path("sha256").asText());
            HttpURLConnection bad=request(base+"/api/tasks","{not json}",cookie);
            assertEquals(400,bad.getResponseCode());bad.disconnect();
            String delete=base+"/api/tasks/"+t.id+"/delete";
            HttpURLConnection denied=request(delete,"{\"confirmation\":\"delete-task\"}",null);
            assertEquals(403,denied.getResponseCode());denied.disconnect();
            HttpURLConnection admin=request(base+"/api/system/login","{\"token\":\""+TOKEN+"\"}",null);
            assertEquals(200,admin.getResponseCode());
            String adminCookie=admin.getHeaderField("Set-Cookie").split(";")[0];admin.disconnect();
            HttpURLConnection deleted=request(delete,"{\"confirmation\":\"delete-task\"}",adminCookie);
            assertEquals(200,deleted.getResponseCode());read(deleted.getInputStream());deleted.disconnect();
            assertFalse(Files.exists(s.jobs.resolve(t.id)));
            HttpURLConnection gone=request(base+"/api/tasks/"+t.id,null,cookie);assertEquals(400,gone.getResponseCode());gone.disconnect();
        }
    }

    static HttpURLConnection request(String url,String body,String cookie)throws Exception{
        HttpURLConnection c=(HttpURLConnection)new URL(url).openConnection();c.setConnectTimeout(5000);c.setReadTimeout(5000);
        if(cookie!=null)c.setRequestProperty("Cookie",cookie);
        if(body!=null){c.setRequestMethod("POST");c.setDoOutput(true);c.setRequestProperty("Content-Type","application/json");try(java.io.OutputStream out=c.getOutputStream()){out.write(body.getBytes(StandardCharsets.UTF_8));}}
        return c;
    }

    static byte[] read(InputStream in)throws Exception{
        try(InputStream input=in;ByteArrayOutputStream out=new ByteArrayOutputStream()){Extractor.copy(input,out);return out.toByteArray();}
    }

    Query selectedHeader(Settings s) throws Exception {
        java.util.Properties properties=new java.util.Properties();
        properties.setProperty("hdfs.browse.root",s.browseRoot);
        Settings presets=Settings.fromProperties(properties);
        Query q=new Query();q.header=new Query.HeaderSelection();
        q.header.id="chosen-header";q.header.name="独立包头";q.header.version="1";
        q.header.rule=presets.protocols.get("suzhou6").rule;
        q.hdfsPaths=Collections.singletonList("2026-11-12/a.parquet");
        q.start="2026-11-12T08:00:00";q.end="2026-11-12T08:00:01";
        q.vehicles=Collections.singletonList("1");return q;
    }
    @Test void taskHeaderWorksWithoutAnyConfiguredLinesAndIsRetainedAcrossRestart() throws Exception {
        Settings s=settings();parquet(s,"2026-11-12/a.parquet",packet(1,TIME,1,0),packet(2,TIME,1,0));
        s.browseRoot=temp.resolve("backup").toUri().toString();s.lines.clear();
        Query q=selectedHeader(s);
        SamplePreview sample=SamplePreview.read(s,q);assertEquals(2,sample.rows);assertEquals(1,sample.matched);
        assertEquals("独立包头",sample.protocol);
        String id;
        try(TaskStore store=new TaskStore(s)) {
            ExportTask task=store.create(q);id=task.id;
            long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(15);
            while((task.state.equals("QUEUED")||task.state.equals("RUNNING"))&&System.nanoTime()<deadline)Thread.sleep(20);
            assertEquals("SUCCEEDED",task.state);assertEquals(1,task.matched);
            assertEquals("chosen-header",task.details.protocol.id);
        }
        try(TaskStore store=new TaskStore(s)) {
            ExportTask restored=store.get(id);
            assertTrue(restored.downloadable());assertEquals("独立包头",restored.query.header.name);
            assertEquals("独立包头",restored.details.protocol.name);
        }
        Query missing=new Query();missing.hdfsPaths=q.hdfsPaths;
        assertThrows(IllegalArgumentException.class,()->missing.validate(s));
    }
    @Test void timeBoundsMayBeOmittedIndependently() throws Exception {
        Settings s = settings();
        s.browseRoot = temp.resolve("backup").toUri().toString();
        Query q = selectedHeader(s);
        q.end = "";
        q.validate(s);
        assertEquals(Long.MAX_VALUE, q.endMs());
        assertEquals(TIME, q.startMs());

        q.start = null;
        q.end = "2026-11-12T08:00:00";
        q.validate(s);
        assertEquals(Long.MIN_VALUE, q.startMs());
        assertEquals(TIME, q.endMs());
        assertFalse(q.matches(new Header("1", TIME, 1, 0)));

        q.start = q.end;
        assertThrows(IllegalArgumentException.class, () -> q.validate(s));
    }

    @Test void browsePagesIncludeAllEntriesAndFilterEntireDirectory() throws Exception {
        Settings s = settings();
        s.port = 0;
        java.nio.file.Path directory = Files.createDirectory(temp.resolve("paged"));
        s.browseRoot = directory.toUri().toString();
        Files.createDirectory(directory.resolve("zzz-dir"));
        Files.createFile(directory.resolve("_SUCCESS"));
        for (int i = 0; i < 1001; i++) {
            Files.createFile(directory.resolve(String.format(java.util.Locale.ROOT, "part-%04d.parquet", i)));
        }
        try (DownloadServer server = new DownloadServer(s, TOKEN, null)) {
            server.start();
            String endpoint = "http://127.0.0.1:" + server.port() + "/api/files?path=";
            HttpURLConnection legacy = request(endpoint, null, null);
            legacy.setReadTimeout(45000);
            assertEquals(200, legacy.getResponseCode());
            com.fasterxml.jackson.databind.JsonNode limited = Extractor.JSON.readTree(legacy.getInputStream());
            legacy.disconnect();
            assertEquals(1000, limited.get("entries").size());
            assertTrue(limited.get("truncated").asBoolean());
            assertFalse(limited.has("page"));

            List<String> seen = new ArrayList<>();
            for (int page = 1; page <= 2; page++) {
                HttpURLConnection response = request(endpoint + "&page=" + page + "&pageSize=1000", null, null);
                response.setReadTimeout(45000);
                assertEquals(200, response.getResponseCode());
                com.fasterxml.jackson.databind.JsonNode view = Extractor.JSON.readTree(response.getInputStream());
                response.disconnect();
                assertEquals(page, view.get("page").asInt());
                assertEquals(2, view.get("pages").asInt());
                assertEquals(1002, view.get("total").asInt());
                assertFalse(view.get("truncated").asBoolean());
                for (com.fasterxml.jackson.databind.JsonNode item : view.get("entries")) seen.add(item.get("name").asText());
            }
            assertEquals(1002, new java.util.HashSet<>(seen).size());
            assertEquals("zzz-dir", seen.get(0));
            assertEquals("part-1000.parquet", seen.get(1001));

            HttpURLConnection filtered = request(endpoint + "&page=99&pageSize=100&q=PART-1000", null, null);
            filtered.setReadTimeout(45000);
            assertEquals(200, filtered.getResponseCode());
            com.fasterxml.jackson.databind.JsonNode view = Extractor.JSON.readTree(filtered.getInputStream());
            filtered.disconnect();
            assertEquals(1, view.get("page").asInt());
            assertEquals(1, view.get("total").asInt());
            assertEquals("part-1000.parquet", view.get("entries").get(0).get("name").asText());

            HttpURLConnection invalid = request(endpoint + "&pageSize=1001", null, null);
            assertEquals(400, invalid.getResponseCode());
            invalid.disconnect();
        }
    }

    @Test void browseEstimateAndOriginalDownloadWorkWithoutLinesOrHeader() throws Exception {
        Settings s=settings();s.port=0;
        parquet(s,"2026-11-12/a.parquet",new byte[]{0});
        s.browseRoot=temp.resolve("backup").toUri().toString();s.lines.clear();
        try(DownloadServer server=new DownloadServer(s,TOKEN,null)) {
            server.start();String base="http://127.0.0.1:"+server.port();
            HttpURLConnection browse=request(base+"/api/files?path=",null,null);
            assertEquals(200,browse.getResponseCode());assertTrue(Extractor.JSON.readTree(browse.getInputStream()).get("entries").size()>0);browse.disconnect();
            Query q=new Query();q.format="source";q.hdfsPaths=Collections.singletonList("2026-11-12/a.parquet");
            HttpURLConnection estimate=request(base+"/api/files/preview",Extractor.JSON.writeValueAsString(q),null);
            assertEquals(200,estimate.getResponseCode());assertEquals(1,Extractor.JSON.readTree(estimate.getInputStream()).get("files").asInt());estimate.disconnect();
            assertThrows(IllegalArgumentException.class,()->SamplePreview.read(s,q));
            HttpURLConnection created=request(base+"/api/tasks",Extractor.JSON.writeValueAsString(q),null);
            assertEquals(202,created.getResponseCode());String id=Extractor.JSON.readTree(created.getInputStream()).get("id").asText();created.disconnect();
            String state="";long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(15);
            while(System.nanoTime()<deadline) {
                HttpURLConnection poll=request(base+"/api/tasks/"+id,null,null);
                state=Extractor.JSON.readTree(poll.getInputStream()).get("state").asText();poll.disconnect();
                if(state.equals("SUCCEEDED")||state.equals("FAILED"))break;
                Thread.sleep(20);
            }
            assertEquals("SUCCEEDED",state);
        }
    }
}
