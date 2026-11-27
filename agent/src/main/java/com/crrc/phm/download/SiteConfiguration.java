package com.crrc.phm.download;

import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Properties;
import java.util.Set;

/**
 * Stores site-managed configuration in SQLite beside the deployment file.
 *
 * @author Jin GuoYang
 * @since 2026/11/27
 */
final class SiteConfiguration {
    private static final Set<String> KEYS = new HashSet<>(Arrays.asList("hdfs.browse.root", "jobs.directory",
            "jobs.directory.identity", "retention.days", "retention.bytes", "limits.free.bytes",
            "disk.warn.free.percent", "disk.warn.free.bytes", "lines"));
    private final Path bootstrap;
    private final String database;

    SiteConfiguration(Path bootstrap) throws IOException {
        this.bootstrap = bootstrap.toAbsolutePath();
        Path dbFile = this.bootstrap.resolveSibling(this.bootstrap.getFileName() + ".sqlite");
        database = "jdbc:sqlite:" + dbFile;
        try (Connection db = open(); Statement schema = db.createStatement()) {
            schema.executeUpdate("CREATE TABLE IF NOT EXISTS site_config (" +
                    "id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, properties TEXT NOT NULL)");
            try (PreparedStatement init = db.prepareStatement("INSERT OR IGNORE INTO site_config VALUES(1,0,?)")) {
                init.setString(1, serialize(readBootstrap()));
                init.executeUpdate();
            }
        } catch (SQLException e) {
            throw new IOException("无法初始化站点 SQLite 配置", e);
        }
    }

    private Connection open() throws SQLException {
        Connection db = DriverManager.getConnection(database);
        try (Statement setup = db.createStatement()) {
            setup.execute("PRAGMA busy_timeout=5000");
            return db;
        } catch (SQLException e) {
            db.close();
            throw e;
        }
    }

    private Properties readBootstrap() throws IOException {
        if (Files.isSymbolicLink(bootstrap) || !Files.isRegularFile(bootstrap) || Files.size(bootstrap) > 1024 * 1024) {
            throw new IOException("部署文件不可安全读取");
        }
        Properties properties = new Properties();
        try (Reader reader = Files.newBufferedReader(bootstrap, StandardCharsets.UTF_8)) {
            properties.load(reader);
        }
        return properties;
    }

    Properties read() throws IOException {
        Properties properties = readBootstrap();
        try (Connection db = open(); Statement stmt = db.createStatement();
             ResultSet snapshot = stmt.executeQuery("SELECT properties FROM site_config WHERE id=1")) {
            if (!snapshot.next()) throw new IOException("站点配置记录不存在");
            properties.keySet().removeIf(key -> managed(key.toString()));
            properties.load(new StringReader(snapshot.getString(1)));
            return properties;
        } catch (SQLException e) {
            throw new IOException("无法读取站点 SQLite 配置", e);
        }
    }

    String revision() throws IOException {
        try (Connection db = open(); Statement stmt = db.createStatement();
             ResultSet snapshot = stmt.executeQuery("SELECT revision FROM site_config WHERE id=1")) {
            if (!snapshot.next()) throw new IOException("站点配置记录不存在");
            return snapshot.getLong(1) + ":" + Extractor.sha256(bootstrap);
        } catch (SQLException e) {
            throw new IOException("无法读取站点配置版本", e);
        }
    }

    void write(Properties p, String expected) throws IOException {
        String[] token = expected.split(":", 2);
        if (token.length != 2 || !token[1].equals(Extractor.sha256(bootstrap))) {
            throw new IllegalStateException("部署配置已被修改，请刷新后重试");
        }
        try (Connection db = open();
             PreparedStatement write = db.prepareStatement("UPDATE site_config SET properties=?, revision=revision+1 " +
                     "WHERE id=1 AND revision=?")) {
            write.setString(1, serialize(p));
            write.setLong(2, Long.parseLong(token[0]));
            if (write.executeUpdate() != 1) {
                throw new IllegalStateException("站点配置已被修改，请刷新后重试");
            }
        } catch (SQLException e) {
            throw new IOException("无法保存站点 SQLite 配置", e);
        }
    }

    private static boolean managed(String key) {
        return KEYS.contains(key) || key.startsWith("line.") || key.startsWith("header.");
    }

    private static String serialize(Properties all) throws IOException {
        Properties selected = new Properties();
        for (String key : all.stringPropertyNames()) {
            if (managed(key)) selected.setProperty(key, all.getProperty(key));
        }
        StringWriter text = new StringWriter();
        selected.store(text, null);
        return text.toString();
    }
}

