package com.crrc.phm.download;

import org.apache.hadoop.fs.Path;
import org.apache.parquet.example.data.Group;
import org.apache.parquet.hadoop.ParquetReader;
import org.apache.parquet.hadoop.example.GroupReadSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.time.Instant;
import java.util.Collections;
import java.util.List;
import java.util.TreeSet;
import java.util.UUID;
import java.util.stream.Collectors;
import java.util.zip.ZipFile;

import static org.junit.jupiter.api.Assertions.*;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/** Opt-in real-file integration, always read-only against the supplied source directory. */
class RealParquetTest {
    @TempDir java.nio.file.Path temp;

    @Test void suzhou5OriginalFilesRemainByteIdentical() throws Exception {
        String folder=System.getProperty("raw.sample.directory");
        assumeTrue(folder!=null,"Set raw.sample.directory to a real yyyy-MM-dd directory");
        java.nio.file.Path day=java.nio.file.Paths.get(folder).toAbsolutePath();
        Settings s=new Settings();s.jobs=temp.resolve("jobs");s.minFreeBytes=0;
        s.hadoop.set("fs.file.impl","org.apache.hadoop.fs.RawLocalFileSystem");
        s.lines.put("suzhou5",new Settings.Line("苏州5号线",day.getParent().toUri().toString(),"suzhou5"));
        List<java.nio.file.Path> files;
        try(java.util.stream.Stream<java.nio.file.Path> walk=Files.walk(day)){
            files=walk.filter(p->p.getFileName().toString().endsWith(".parquet")).sorted().collect(Collectors.toList());
        }
        assertFalse(files.isEmpty());
        TreeSet<String> vehicles=new TreeSet<>();long rows=0,earliest=Long.MAX_VALUE,latest=Long.MIN_VALUE;
        for(java.nio.file.Path file:files){
            try(ParquetReader<Group> reader=ParquetReader.builder(new GroupReadSupport(),new Path(file.toUri())).withConf(s.hadoop).build()){
                Group g;
                while((g=reader.read())!=null){
                    Header h=Header.parse("suzhou5",g.getBinary("data",0).getBytes());
                    vehicles.add(h.vehicle);rows++;earliest=Math.min(earliest,h.time);latest=Math.max(latest,h.time);
                }
            }
        }
        System.out.println("REAL_SAMPLE files="+files.size()+" rows="+rows+" vehicles="+vehicles
                +" first="+Instant.ofEpochMilli(earliest)+" last="+Instant.ofEpochMilli(latest));
        assertTrue(rows>0);
        Query previewQuery = new Query();
        previewQuery.line = "suzhou5";
        previewQuery.paths = Collections.singletonList(day.getFileName().toString());
        SamplePreview preview = SamplePreview.read(s, previewQuery);
        assertEquals(files.size(), preview.files);
        if (preview.issues.isEmpty()) {
            assertTrue(preview.matched > 0);
            assertEquals(0, preview.badRows);
        }
        System.out.println("REAL_PREVIEW sampledFiles="+preview.sampledFiles.size()+" read="+preview.rows
                +" matched="+preview.matched+" issues="+preview.issues.size());
        ExportTask t=new ExportTask();t.id=UUID.randomUUID().toString();t.created=Instant.now().toString();t.state="RUNNING";
        Query q=new Query();q.line="suzhou5";q.format="source";q.start="2000-01-01T00:00:00";q.end="2100-01-01T00:00:00";
        q.scanStart=day.getFileName().toString();q.scanEnd=q.scanStart;q.vehicles=Collections.singletonList(vehicles.first());t.query=q;
        Files.createDirectories(s.jobs.resolve(t.id));q.validate(s);
        new Extractor(s).run(t,s.jobs.resolve(t.id),()->{});
        assertEquals("SUCCEEDED",t.state);
        try(ZipFile zip=new ZipFile(s.jobs.resolve(t.id).resolve("result.zip").toFile())){
            Extractor.Source[] sources=Extractor.JSON.readValue(zip.getInputStream(zip.getEntry("sources.json")),Extractor.Source[].class);
            int copied=0;
            for(Extractor.Source source:sources)if(source.entry!=null){
                byte[] bytes=DownloadTest.read(zip.getInputStream(zip.getEntry(source.entry)));
                assertEquals(Extractor.sha256(java.nio.file.Paths.get(java.net.URI.create(source.path))),Extractor.hex(Extractor.digest().digest(bytes)));
                copied++;
            }
            assertTrue(copied>0);
            System.out.println("REAL_EXPORT files="+copied+" matched="+t.matched+" zipBytes="+t.outputBytes);
        }
    }
}
