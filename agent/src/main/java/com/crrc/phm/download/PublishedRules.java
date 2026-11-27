package com.crrc.phm.download;

import com.fasterxml.jackson.databind.JsonNode;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;

/**
 * Persists the active download rule for each site line.
 *
 * @author Jin GuoYang
 * @since 2026/11/27
 */
final class PublishedRules {
    private final Settings settings;
    private final String database;

    public static final class Publication {
        public String expectedSha256;
        public String id;
        public String name;
        public String version;
        public JsonNode rule;
    }

    PublishedRules(Settings settings, Path file) throws IOException {
        this.settings = settings;
        this.database = "jdbc:sqlite:" + file;
        try (Connection db = open(); Statement statement = db.createStatement()) {
            statement.executeUpdate("CREATE TABLE IF NOT EXISTS published_rules(line TEXT PRIMARY KEY, doc TEXT NOT NULL)");
            try (ResultSet saved = statement.executeQuery("SELECT line, doc FROM published_rules")) {
                while (saved.next()) {
                    String lineId = saved.getString(1);
                    Settings.Line line = settings.lines.get(lineId);
                    if (line != null) {
                        Publication publication = Extractor.JSON.readValue(saved.getString(2), Publication.class);
                        settings.lines.put(lineId, published(line, publication));
                    }
                }
            }
        } catch (SQLException e) {
            throw new IOException("无法读取已下发的协议规则", e);
        }
    }

    private Connection open() throws SQLException {
        Connection db = DriverManager.getConnection(database);
        try (Statement statement = db.createStatement()) {
            statement.execute("PRAGMA busy_timeout=5000");
            return db;
        } catch (SQLException e) {
            db.close();
            throw e;
        }
    }

    ProtocolSnapshot get(String lineId) {
        return line(lineId).protocol;
    }

    synchronized ProtocolSnapshot publish(String lineId, Publication request) throws IOException {
        Settings.Line current = line(lineId);
        if (!current.protocol.sha256.equals(request.expectedSha256)) {
            throw new IllegalStateException("站点协议已经变化，请刷新差异后重试");
        }
        Settings.Line next = published(current, request);
        try (Connection db = open();
             PreparedStatement update = db.prepareStatement("INSERT OR REPLACE INTO published_rules(line,doc) VALUES(?,?)")) {
            update.setString(1, lineId);
            update.setString(2, Extractor.JSON.writeValueAsString(request));
            update.executeUpdate();
        } catch (SQLException e) {
            throw new IOException("无法保存已下发的协议规则", e);
        }
        settings.lines.put(lineId, next);
        return next.protocol;
    }

    private Settings.Line line(String id) {
        Settings.Line line = settings.lines.get(id);
        if (line == null) {
            throw new IllegalArgumentException("请先在站点启用线路");
        }
        return line;
    }

    private static Settings.Line published(Settings.Line current, Publication request) throws IOException {
        if (request.id == null || !request.id.matches("[a-zA-Z0-9_-]{1,64}")
                || blank(request.name, 100) || blank(request.version, 64)
                || request.rule == null || !request.rule.isObject()) {
            throw new IllegalArgumentException("协议规则标识、名称、版本或内容无效");
        }
        // Confirm the rule satisfies the same bounded field contract as the legacy Agent.
        CustomHeader header;
        try {
            header = Extractor.JSON.treeToValue(request.rule, CustomHeader.class);
        } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
            throw new IllegalArgumentException("包头规则字段或类型不受支持", e);
        }
        header.validate();
        Settings.Line next = new Settings.Line(current.name, current.root, Settings.SHARED + request.id,
                current.city, header, request.name);
        ProtocolSnapshot snapshot = next.protocol;
        snapshot.version = request.version;
        snapshot.content = request.rule;
        java.security.MessageDigest digest = Extractor.digest();
        digest.update(snapshot.sha256.getBytes(StandardCharsets.UTF_8));
        digest.update((byte) 0);
        digest.update(request.version.getBytes(StandardCharsets.UTF_8));
        digest.update((byte) 0);
        digest.update(request.name.getBytes(StandardCharsets.UTF_8));
        snapshot.sha256 = Extractor.hex(digest.digest());
        return next;
    }

    private static boolean blank(String value, int length) {
        return value == null || value.trim().isEmpty() || value.length() > length
                || value.chars().anyMatch(Character::isISOControl);
    }
}
