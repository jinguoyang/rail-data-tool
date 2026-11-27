package com.crrc.phm.download;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;

import static org.junit.jupiter.api.Assertions.*;

class SystemSettingsTest {
    @TempDir Path temp;

    @Test void savesRetentionAndCustomProtocolAndRejectsStaleOrInvalidChanges() throws Exception {
        Path file = temp.resolve("config.properties");
        Files.write(file, Arrays.asList("lines=suzhou6", "hdfs.browse.root=/backup", "retention.days=3",
                "retention.bytes=10000000000", "http.port=8077", "limits.files=8731", "extra.untouched=keep"), StandardCharsets.UTF_8);
        Settings active = Settings.load(file);
        SystemSettings manager = new SystemSettings(file, active.jobs);
        SystemSettings.View original = manager.view();
        assertEquals(17, original.protocols.size());
        assertEquals("suzhou6", original.lines.get(0).parser);
        SystemSettings.View pending = manager.view();
        assertFalse(pending.values.containsKey("http.port"));
        assertFalse(pending.values.containsKey("hadoop.conf.dir"));
        assertFalse(pending.values.containsKey("limits.files"));
        pending.values.put("retention.days", "90");
        pending.values.put("retention.bytes", "24000000000");
        SystemSettings.Line line = new SystemSettings.Line();
        line.id = "customExample";
        line.name = "车号和频率测试";
        line.city = "测试城市";
        line.parser = "shared:test";
        Settings.Protocol protocol = new Settings.Protocol();
        protocol.id = "test";
        protocol.name = "测试包头";
        protocol.rule = new CustomHeader();
        protocol.rule.marker = "48 45 41 44";
        protocol.rule.vehicle = field("ascii", 4, 3, 0);
        protocol.rule.time = field("u32be", 7, 0, 0);
        protocol.rule.millis = field("split100", 11, 0, 0);
        protocol.rule.type = field("u24be", 13, 0, 0);
        protocol.rule.order = field("constant", 0, 0, 258);
        pending.protocols.add(protocol);
        pending.lines.add(line);
        pending.lines.get(0).parser = line.parser;
        assertTrue(manager.save(pending).pendingRestart);
        assertEquals(3, active.retentionDays);
        assertEquals(90, manager.savedRetention(active).days);
        assertEquals(24000000000L, manager.savedRetention(active).bytes);
        Settings restarted = Settings.load(file);
        assertEquals(90, restarted.retentionDays);
        assertEquals(8077, restarted.port);
        assertEquals(8731, restarted.maxFiles);
        assertEquals(24000000000L, restarted.retentionBytes);
        assertEquals("测试城市", restarted.lines.get(line.id).city);
        assertSame(restarted.lines.get("suzhou6").customHeader, restarted.lines.get(line.id).customHeader);
        assertEquals("/backup", restarted.browseRoot);
        byte[] bytes = ByteBuffer.allocate(16).put("HEAD007".getBytes(StandardCharsets.US_ASCII))
                .putInt(1700000000).put(new byte[]{4,32,0,1,0}).array();
        Header decoded = restarted.lines.get(line.id).parse(bytes);
        assertEquals("007", decoded.vehicle);
        assertEquals(1700000000432L, decoded.time);
        assertEquals(256, decoded.type);
        assertEquals(258, decoded.order);
        ProtocolSnapshot snapshot = restarted.lines.get(line.id).protocol;
        assertEquals("test", snapshot.id);
        assertEquals(258, snapshot.rule.path("order").path("value").asInt());
        protocol.rule.order.value = 259;
        ProtocolSnapshot modified = ProtocolSnapshot.capture("test", protocol.name, protocol.rule);
        assertNotEquals(snapshot.sha256, modified.sha256);
        assertEquals(258, snapshot.rule.path("order").path("value").asInt());
        assertThrows(IllegalArgumentException.class, () -> restarted.lines.get(line.id).parse(Arrays.copyOf(bytes, 15)));
        bytes[0] = 0;
        assertThrows(IllegalArgumentException.class, () -> restarted.lines.get(line.id).parse(bytes));
        assertThrows(IllegalStateException.class, () -> manager.save(original));
        assertTrue(new String(Files.readAllBytes(file), StandardCharsets.UTF_8).contains("extra.untouched=keep"));
        assertTrue(Files.isRegularFile(temp.resolve("config.properties.previous")));
        SystemSettings.View bad = manager.view();
        bad.protocols.clear();
        assertThrows(IllegalArgumentException.class, () -> manager.save(bad));
        SystemSettings.View invalidCapacity = manager.view();
        invalidCapacity.values.put("retention.bytes", "-1");
        assertThrows(IllegalArgumentException.class, () -> manager.save(invalidCapacity));
        assertEquals(24000000000L, Settings.load(file).retentionBytes);
    }

    @Test void preflightChecksMigrationSpaceAndRequiresCopiedDirectoryBeforeStartup() throws Exception {
        Path file = temp.resolve("config.properties");
        Path source = temp.resolve("current-jobs");
        Path target = temp.resolve("new-jobs");
        Files.write(file, Arrays.asList("lines=suzhou6", "hdfs.browse.root=/backup", "limits.free.bytes=0",
                "jobs.directory=" + source.toString().replace('\\','/')), StandardCharsets.UTF_8);
        Settings active = Settings.load(file);
        try (TaskStore store = new TaskStore(active)) {
            assertTrue(store.list().isEmpty());
        }
        SystemSettings manager = new SystemSettings(file, active.jobs);
        assertThrows(IllegalArgumentException.class, () -> manager.checkDirectory(source.resolve("nested").toString(), 0));
        Path occupied = Files.createDirectory(temp.resolve("occupied"));
        Files.write(occupied.resolve("other.txt"), new byte[]{1});
        assertThrows(IllegalArgumentException.class, () -> manager.checkDirectory(occupied.toString(), 0));
        assertFalse(manager.checkDirectory(target.toString(), Long.MAX_VALUE).ready);
        JobsDirectory.Check prospective = manager.checkDirectory(target.toString(), 0);
        assertTrue(prospective.ready);
        assertTrue(prospective.sameFilesystem);
        assertTrue(prospective.sourceBytes > 0);
        assertFalse(Files.exists(target));
        SystemSettings.View edit = manager.view();
        edit.values.put("jobs.directory", target.toString());
        edit.values.put("limits.free.bytes", Long.toString(Long.MAX_VALUE));
        assertThrows(IllegalArgumentException.class, () -> manager.save(edit));
        assertEquals(source, Settings.load(file).jobs);
        edit.values.put("limits.free.bytes", "0");
        assertTrue(manager.save(edit).pendingRestart);
        Settings migrated = Settings.load(file);
        assertNotNull(migrated.jobsIdentity);
        assertThrows(java.io.IOException.class, () -> new TaskStore(migrated));
        assertFalse(Files.exists(target));
        Files.createDirectory(target);
        try (java.nio.file.DirectoryStream<Path> files = Files.newDirectoryStream(source)) {
            for (Path path : files) Files.copy(path, target.resolve(path.getFileName()));
        }
        try (TaskStore store = new TaskStore(migrated)) {
            assertTrue(store.list().isEmpty());
        }
        assertTrue(Files.isRegularFile(source.resolve("tasks.sqlite")));
    }

    private static CustomHeader.Field field(String encoding, int offset, int length, int value) {
        CustomHeader.Field f = new CustomHeader.Field();
        f.encoding = encoding;
        f.offset = offset;
        f.length = length;
        f.value = value;
        return f;
    }
}
