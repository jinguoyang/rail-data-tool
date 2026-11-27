package com.crrc.phm.download;

import java.io.IOException;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;

/** Single local writer; no database server or network connection. */
final class TaskDatabase implements AutoCloseable {
    private final Connection connection;

    TaskDatabase(Path file) throws IOException {
        Connection opened = null;
        try {
            opened = DriverManager.getConnection("jdbc:sqlite:" + file.toAbsolutePath());
            try (Statement s = opened.createStatement()) {
                s.execute("PRAGMA busy_timeout=5000");
                s.execute("PRAGMA journal_mode=WAL");
                s.execute("PRAGMA synchronous=FULL");
                try (ResultSet r = s.executeQuery("PRAGMA user_version")) {
                    if (r.next() && r.getInt(1) > 1) throw new SQLException("Database schema is newer than this service");
                }
                s.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, state TEXT NOT NULL, created TEXT NOT NULL, payload TEXT NOT NULL)");
                boolean hasDetails = false;
                try (ResultSet columns = s.executeQuery("PRAGMA table_info(tasks)")) {
                    while (columns.next()) if ("details".equals(columns.getString("name"))) hasDetails = true;
                }
                // Keep the existing payload readable by the previous release during a rollback.
                if (!hasDetails) s.execute("ALTER TABLE tasks ADD COLUMN details TEXT");
                s.execute("PRAGMA user_version=1");
                try (ResultSet r = s.executeQuery("PRAGMA quick_check")) {
                    if (!r.next() || !"ok".equals(r.getString(1))) throw new SQLException("Task database integrity check failed");
                }
            }
            connection = opened;
        } catch (SQLException e) {
            if (opened != null) try { opened.close(); } catch (SQLException ignored) { }
            throw new IOException("Cannot initialize task database", e);
        }
    }

    synchronized List<ExportTask> load() throws IOException {
        List<ExportTask> tasks = new ArrayList<>();
        try (Statement s = connection.createStatement(); ResultSet r = s.executeQuery("SELECT id,payload,details FROM tasks")) {
            while (r.next()) {
                ExportTask task = Extractor.JSON.readValue(r.getString(2), ExportTask.class);
                if (!r.getString(1).equals(task.id) || !task.id.matches("[0-9a-f-]{36}")) throw new IOException("Invalid stored task identity");
                String details = r.getString(3);
                if (details != null) task.details = Extractor.JSON.readValue(details, ExportTask.Details.class);
                tasks.add(task);
            }
        } catch (SQLException e) { throw new IOException("Cannot load task database", e); }
        return tasks;
    }

    synchronized void save(ExportTask task) throws IOException {
        try (PreparedStatement s = connection.prepareStatement("INSERT INTO tasks(id,state,created,payload,details) VALUES(?,?,?,?,?) "
                + "ON CONFLICT(id) DO UPDATE SET state=excluded.state, payload=excluded.payload, details=excluded.details")) {
            s.setString(1, task.id);
            s.setString(2, task.state);
            s.setString(3, task.created);
            com.fasterxml.jackson.databind.node.ObjectNode payload = Extractor.JSON.valueToTree(task);
            com.fasterxml.jackson.databind.JsonNode details = payload.remove("details");
            s.setString(4, Extractor.JSON.writeValueAsString(payload));
            s.setString(5, details == null ? null : Extractor.JSON.writeValueAsString(details));
            s.executeUpdate();
        } catch (SQLException e) { throw new IOException("Cannot persist task state", e); }
    }

    @Override public synchronized void close() throws IOException {
        try { connection.close(); }
        catch (SQLException e) { throw new IOException("Cannot close task database", e); }
    }

    synchronized void deleteTask(String id) throws IOException {
        try (PreparedStatement s = connection.prepareStatement("DELETE FROM tasks WHERE id=? AND state='DELETING'")) {
            s.setString(1, id);
            s.executeUpdate();
        } catch (SQLException e) { throw new IOException("Cannot delete task record", e); }
    }
}
