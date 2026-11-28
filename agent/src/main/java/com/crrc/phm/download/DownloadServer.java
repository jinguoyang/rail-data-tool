package com.crrc.phm.download;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

public final class DownloadServer implements AutoCloseable {
    private final Settings settings;
    private final TaskStore store;
    private final HttpServer server;
    private final String adminToken;
    private final SystemSettings systemSettings;
    private final PublishedRules publishedRules;
    private final ConcurrentHashMap<String, Long> adminSessions = new ConcurrentHashMap<>();
    private final Semaphore downloads = new Semaphore(2);
    private final ThreadPoolExecutor requests = new ThreadPoolExecutor(8, 8, 0, TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(64), new ThreadPoolExecutor.AbortPolicy());
    private final java.util.concurrent.Semaphore previewPermit = new java.util.concurrent.Semaphore(1);

    DownloadServer(Settings settings, String adminToken, java.nio.file.Path configFile) throws IOException {
        this(settings, adminToken, configFile, null);
    }

    private DownloadServer(Settings settings, String adminToken, java.nio.file.Path configFile,
                           SiteConfiguration database) throws IOException {
        if (adminToken != null && adminToken.trim().isEmpty()) throw new IllegalArgumentException("管理口令不能为空");
        this.settings = settings;
        this.adminToken = adminToken;
        this.systemSettings = configFile == null || adminToken == null ? null : new SystemSettings(configFile, settings.jobs, database);
        store = new TaskStore(settings, configFile == null ? null
                : configFile.toAbsolutePath().resolveSibling(".rail-uninstall-maintenance"));
        try {
            publishedRules = new PublishedRules(settings, settings.jobs.resolve("tasks.sqlite"));
            server = HttpServer.create(new InetSocketAddress(settings.bind, settings.port), 32);
        } catch (IOException | RuntimeException e) {
            try {
                store.close();
            } catch (IOException cleanup) {
                e.addSuppressed(cleanup);
            }
            throw e;
        }
        server.setExecutor(requests);
        server.createContext("/", this::handle);
    }

    public void start() { server.start(); }
    public int port() { return server.getAddress().getPort(); }

    private void handle(HttpExchange exchange) throws IOException {
        try {
            exchange.getResponseHeaders().set("X-Content-Type-Options", "nosniff");
            exchange.getResponseHeaders().set("X-Frame-Options", "DENY");
            exchange.getResponseHeaders().set("Cache-Control", "no-store");
            exchange.getResponseHeaders().set("Referrer-Policy", "no-referrer");
            exchange.getResponseHeaders().set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'");
            String path = exchange.getRequestURI().getPath();
            String method = exchange.getRequestMethod();
            if (path.equals("/api/maintenance") && method.equals("GET")
                    && exchange.getRemoteAddress().getAddress().isLoopbackAddress()) {
                json(exchange, 200, store.maintenanceStatus(exchange.getRequestHeaders().getFirst("X-Rail-Maintenance")));
            } else if (path.startsWith("/api/system/")) {
                system(exchange, path, method);
            } else if (method.equals("GET") && path.matches("/api/rules/[a-zA-Z0-9_-]{1,64}")) {
                json(exchange, 200, publishedRules.get(path.substring("/api/rules/".length())));
            } else if (path.equals("/api/disk") && method.equals("GET")) {
                json(exchange, 200, store.diskSpace());
            } else if (path.equals("/api/health/hdfs") && method.equals("GET")) {
                DirectoryBrowser.probe(settings, parameters(exchange).get("line"));
                json(exchange, 200, Collections.singletonMap("ok", true));
            } else if (path.equals("/api/files") && method.equals("GET")) {
                Map<String, String> args = new HashMap<>();
                String query = exchange.getRequestURI().getRawQuery();
                if (query != null) for (String pair : query.split("&")) {
                    String[] kv = pair.split("=", 2);
                    args.put(java.net.URLDecoder.decode(kv[0], "UTF-8"),
                            kv.length == 1 ? "" : java.net.URLDecoder.decode(kv[1], "UTF-8"));
                }
                json(exchange, 200, DirectoryBrowser.list(settings, args.get("line"), args.get("path")));
            } else if (path.equals("/api/files/preview") && method.equals("POST")) {
                Query query = read(exchange, Query.class);
                Settings.Line line = settings.lines.get(query.line);
                if (line == null || (query.paths == null && query.hdfsPaths == null)) throw new IllegalArgumentException("请选择线路和数据路径");
                ExportTask preview = new ExportTask();
                preview.query = query;
                org.apache.hadoop.fs.Path root = query.scanRoot(settings);
                try (org.apache.hadoop.fs.FileSystem fs = org.apache.hadoop.fs.FileSystem.newInstance(root.toUri(), settings.hadoop)) {
                    List<Extractor.Source> files = new Extractor(settings).discover(fs, root, preview, false);
                    Map<String, Object> result = new HashMap<>();
                    result.put("files", files.size());
                    result.put("bytes", files.stream().mapToLong(f -> f.size).sum());
                    json(exchange, 200, result);
                }
            } else if (path.equals("/api/files/sample") && method.equals("POST")) {
                if (!previewPermit.tryAcquire()) {
                    json(exchange, 429, Collections.singletonMap("error", "正在试读另一份样本，请稍后再试"));
                    return;
                }
                try {
                    Query query = read(exchange, Query.class);
                    json(exchange, 200, SamplePreview.read(settings, query));
                } finally {
                    previewPermit.release();
                }
            } else if (path.equals("/api/config") && method.equals("GET")) {
                List<Map<String, String>> lines = new ArrayList<>();
                settings.lines.forEach((id, line) -> {
                    Map<String, String> item = new HashMap<>();
                    item.put("id", id);
                    item.put("name", line.name);
                    item.put("parser", line.parser);
                    item.put("protocolSha256", line.protocol.sha256);
                    item.put("protocolName", line.protocol.name);
                    item.put("city", line.city);
                    lines.add(item);
                    if (line.root == null) return;
                    String root = settings.browseRoot == null ? line.root : settings.browseRoot;
                    org.apache.hadoop.fs.Path parent = new org.apache.hadoop.fs.Path(root);
                    org.apache.hadoop.fs.Path child = new org.apache.hadoop.fs.Path(line.root);
                    String parentPath = parent.toUri().getPath().replaceAll("/$", "");
                    String childPath = child.toUri().getPath().replaceAll("/$", "");
                    if (java.util.Objects.equals(parent.toUri().getAuthority(), child.toUri().getAuthority())
                            && java.util.Objects.equals(parent.toUri().getScheme(), child.toUri().getScheme())) {
                        if (childPath.equals(parentPath)) item.put("browsePrefix", "");
                        else if (childPath.startsWith(parentPath + "/")) item.put("browsePrefix", childPath.substring(parentPath.length() + 1));
                    }
                });
                Map<String, Object> config = new HashMap<>();
                config.put("version", "2.1.21");
                config.put("pid", TaskStore.processId());
                config.put("lines", lines);
                config.put("maxDays", settings.maxDays);
                config.put("timezone", "UTC+08:00");
                config.put("retentionDays", settings.retentionDays);
                config.put("retentionBytes", settings.retentionBytes);
                if (systemSettings != null) config.put("savedRetention", systemSettings.savedRetention(settings));
                config.put("systemManagement", systemSettings != null);
                config.put("sharedHdfsRoot", settings.browseRoot != null);
                config.put("agentHdfsHealth", true);
                config.put("directSourceDownload", true);
                config.put("taskDeletion", adminToken != null);
                json(exchange, 200, config);
            } else if (path.equals("/api/tasks") && method.equals("GET")) {
                Map<String, String> parameters = parameters(exchange);
                Object tasks = parameters.isEmpty() ? store.list() : store.page(parameters);
                writeJson(exchange, 200, Extractor.JSON.writerWithView(ExportTask.class).writeValueAsBytes(tasks));
            } else if (path.equals("/api/tasks") && method.equals("POST")) {
                json(exchange, 202, store.create(read(exchange, Query.class)));
            } else if (path.matches("/api/tasks/[0-9a-f-]{36}(/cancel|/download|/delete)?")) {
                String[] parts = path.split("/");
                ExportTask task = store.get(parts[3]);
                if (parts.length == 4 && method.equals("GET")) {
                    json(exchange, 200, task);
                } else if (parts.length == 5 && parts[4].equals("delete") && method.equals("POST")) {
                    if (!requireAdmin(exchange)) return;
                    requireConfirmation(exchange, "delete-task");
                    store.delete(task.id);
                    json(exchange, 200, Collections.singletonMap("deleted", true));
                } else if (parts.length == 5 && parts[4].equals("cancel") && method.equals("POST")) {
                    read(exchange, Map.class);
                    store.cancel(task.id);
                    json(exchange, 200, task);
                } else if (parts.length == 5 && parts[4].equals("download") && (method.equals("GET") || method.equals("HEAD"))) {
                    download(exchange, task);
                } else {
                    json(exchange, 405, Collections.singletonMap("error", "不支持的请求方法"));
                }
            } else {
                json(exchange, 404, Collections.singletonMap("error", "未找到页面或接口"));
            }
        } catch (IllegalArgumentException | java.time.DateTimeException | NullPointerException e) {
            json(exchange, 400, Collections.singletonMap("error", "请求参数不正确：" + String.valueOf(e.getMessage())));
        } catch (IllegalStateException | TaskStore.CapacityExceeded e) {
            json(exchange, 409, Collections.singletonMap("error", e.getMessage()));
        } catch (Extractor.SourceMissing e) {
            json(exchange, 409, Collections.singletonMap("error", e.getMessage()));
        } catch (IOException e) {
            // Includes clients disconnecting during download. Never log credentials/request bodies.
            System.err.println("HTTP I/O: " + e.getClass().getSimpleName());
            try { json(exchange, 500, Collections.singletonMap("error", "读取或保存失败，请检查服务端日志和磁盘")); }
            catch (IOException ignored) { }
        } finally {
            exchange.close();
        }
    }

    private static boolean hasSession(HttpExchange exchange, Map<String, Long> sessions, String name) {
        String cookie = exchange.getRequestHeaders().getFirst("Cookie");
        if (cookie == null) return false;
        String prefix = name + "=";
        for (String part : cookie.split(";")) {
            if (part.trim().startsWith(prefix)) {
                Long until = sessions.get(part.trim().substring(prefix.length()));
                return until != null && until > System.currentTimeMillis();
            }
        }
        return false;
    }

    private static void newSession(HttpExchange exchange, Map<String, Long> sessions, String name, long seconds) {
        long now = System.currentTimeMillis();
        sessions.entrySet().removeIf(e -> e.getValue() < now);
        if (sessions.size() >= 100) throw new IllegalStateException("会话数量达到限制");
        byte[] random = new byte[32];
        new SecureRandom().nextBytes(random);
        String session = Extractor.hex(random);
        sessions.put(session, now + seconds * 1000L);
        exchange.getResponseHeaders().add("Set-Cookie", name + "=" + session + "; HttpOnly; SameSite=Strict; Path=/; Max-Age=" + seconds);
    }

    private void system(HttpExchange exchange, String path, String method) throws IOException {
        if (path.equals("/api/system/login") && method.equals("POST")) {
            if (adminToken == null) throw new IllegalStateException("管理员验证尚未启用");
            String token = String.valueOf(read(exchange, Map.class).get("token"));
            if (!MessageDigest.isEqual(adminToken.getBytes(StandardCharsets.UTF_8), token.getBytes(StandardCharsets.UTF_8))) {
                json(exchange, 403, Collections.singletonMap("error", "管理口令不正确"));
                return;
            }
            newSession(exchange, adminSessions, "raw_admin", 1800);
            json(exchange, 200, Collections.singletonMap("ok", true));
            return;
        }
        if (!requireAdmin(exchange)) return;
        if (path.equals("/api/system/session") && method.equals("GET")) {
            json(exchange, 200, Collections.singletonMap("ok", true));
            return;
        }
        if (method.equals("POST") && path.matches("/api/system/rules/[a-zA-Z0-9_-]{1,64}")) {
            String id = path.substring("/api/system/rules/".length());
            json(exchange, 200, publishedRules.publish(id, read(exchange, PublishedRules.Publication.class, 65536)));
            return;
        }
        if (systemSettings == null) throw new IllegalStateException("系统管理配置尚未启用");
        if (path.equals("/api/system/config") && method.equals("GET")) {
            json(exchange, 200, systemSettings.view());
        } else if (path.equals("/api/system/config") && method.equals("POST")) {
            json(exchange, 200, systemSettings.save(read(exchange, SystemSettings.View.class, 262144)));
        } else if (path.equals("/api/system/config/check-directory") && method.equals("POST")) {
            Map<?, ?> request = read(exchange, Map.class);
            Object destination = request.get("path");
            if (!(destination instanceof String)) throw new IllegalArgumentException("请输入目标目录");
            json(exchange, 200, systemSettings.checkDirectory((String)destination, Long.parseLong(String.valueOf(request.get("minimumBytes")))));
        } else if (path.equals("/api/system/results") && method.equals("GET")) {
            json(exchange, 200, store.results());
        } else if (path.equals("/api/system/tasks/older-than-30-days") && method.equals("GET")) {
            json(exchange, 200, store.oldTasks(false));
        } else if (path.equals("/api/system/tasks/older-than-30-days") && method.equals("POST")) {
            requireConfirmation(exchange, "delete-old-tasks");
            json(exchange, 200, store.oldTasks(true));
        } else if (method.equals("POST") && path.matches("/api/system/results/[0-9a-f-]{36}/delete")) {
            requireConfirmation(exchange, "delete-result");
            store.deleteResult(path.split("/")[4]);
            json(exchange, 200, Collections.singletonMap("deleted", true));
        } else {
            json(exchange, 404, Collections.singletonMap("error", "未找到管理接口"));
        }
    }

    private boolean requireAdmin(HttpExchange exchange) throws IOException {
        if (hasSession(exchange, adminSessions, "raw_admin")) return true;
        json(exchange, 403, Collections.singletonMap("error", "请先验证管理口令"));
        return false;
    }

    private static void requireConfirmation(HttpExchange exchange, String expected) throws IOException {
        if (!expected.equals(read(exchange, Map.class).get("confirmation"))) {
            throw new IllegalArgumentException("请先确认删除操作");
        }
    }

    private static Map<String, String> parameters(HttpExchange exchange) throws IOException {
        Map<String, String> result = new HashMap<>();
        String query = exchange.getRequestURI().getRawQuery();
        if (query != null) for (String pair : query.split("&")) {
            String[] kv = pair.split("=", 2);
            result.put(java.net.URLDecoder.decode(kv[0], "UTF-8"), kv.length == 1 ? "" : java.net.URLDecoder.decode(kv[1], "UTF-8"));
        }
        return result;
    }

    private static <T> T read(HttpExchange exchange, Class<T> type) throws IOException {
        return read(exchange, type, 16384);
    }

    private static <T> T read(HttpExchange exchange, Class<T> type, int limit) throws IOException {
        String contentType = exchange.getRequestHeaders().getFirst("Content-Type");
        if (contentType == null || !contentType.toLowerCase(java.util.Locale.ROOT).startsWith("application/json")) {
            throw new IllegalArgumentException("请求须使用 application/json");
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int count;
        while ((count = exchange.getRequestBody().read(buffer)) >= 0) {
            if (out.size() + count > limit) throw new IllegalArgumentException("请求内容过长");
            out.write(buffer, 0, count);
        }
        try { return Extractor.JSON.readValue(out.toByteArray(), type); }
        catch (com.fasterxml.jackson.core.JsonProcessingException e) { throw new IllegalArgumentException("JSON格式不正确"); }
    }

    private static void json(HttpExchange exchange, int status, Object object) throws IOException {
        writeJson(exchange, status, Extractor.JSON.writeValueAsBytes(object));
    }

    private static void writeJson(HttpExchange exchange, int status, byte[] bytes) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        exchange.sendResponseHeaders(status, bytes.length);
        exchange.getResponseBody().write(bytes);
    }

    private void download(HttpExchange exchange, ExportTask task) throws IOException {
        java.nio.file.Path path = store.directory(task).resolve("result.zip");
        if (!task.downloadable() || !Files.isRegularFile(path)) throw new IllegalStateException("任务尚无可下载结果");
        if (!downloads.tryAcquire()) throw new IllegalStateException("当前下载较多，请稍后重试");
        boolean pinned = false;
        try {
            store.beginDownload(task);
            pinned = true;
            try (RandomAccessFile file = new RandomAccessFile(path.toFile(), "r")) {
            long size = file.length();
            long start = 0;
            long end = size - 1;
            int status = 200;
            String etag = "\"" + task.sha256 + "\"";
            String range = exchange.getRequestHeaders().getFirst("Range");
            String ifRange = exchange.getRequestHeaders().getFirst("If-Range");
            if (range != null && (ifRange == null || ifRange.equals(etag))) {
                try {
                    if (!range.matches("bytes=\\d+-\\d*")) throw new IllegalArgumentException();
                    String[] bounds = range.substring(6).split("-", -1);
                    start = Long.parseLong(bounds[0]);
                    if (!bounds[1].isEmpty()) end = Math.min(end, Long.parseLong(bounds[1]));
                    if (start >= size || start > end) throw new IllegalArgumentException();
                } catch (IllegalArgumentException e) {
                    exchange.getResponseHeaders().set("Content-Range", "bytes */" + size);
                    exchange.sendResponseHeaders(416, -1);
                    return;
                }
                status = 206;
                exchange.getResponseHeaders().set("Content-Range", "bytes " + start + "-" + end + "/" + size);
            }
            exchange.getResponseHeaders().set("Content-Type", "application/zip");
            exchange.getResponseHeaders().set("Content-Disposition", "attachment; filename=" + task.downloadName());
            exchange.getResponseHeaders().set("Accept-Ranges", "bytes");
            exchange.getResponseHeaders().set("ETag", etag);
            exchange.getResponseHeaders().set("X-Content-SHA256", task.sha256);
            long length = end - start + 1;
            exchange.getResponseHeaders().set("Content-Length", Long.toString(length));
            if (exchange.getRequestMethod().equals("HEAD")) {
                exchange.sendResponseHeaders(status, -1);
                return;
            }
            exchange.sendResponseHeaders(status, length);
            file.seek(start);
            OutputStream out = exchange.getResponseBody();
            byte[] buffer = new byte[65536];
            while (length > 0) {
                int n = file.read(buffer, 0, (int) Math.min(buffer.length, length));
                if (n < 0) throw new IOException("Unexpected end of export");
                out.write(buffer, 0, n);
                length -= n;
            }
            }
        } finally {
            if (pinned) store.endDownload(task);
            downloads.release();
        }
    }

    @Override
    public void close() throws IOException {
        server.stop(1);
        requests.shutdownNow();
        store.close();
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) throw new IllegalArgumentException("Usage: java -jar rail-data-agent-2.1.21.jar config.properties");
        // Bound slow clients. Set before constructing the JDK HTTP server implementation.
        System.setProperty("sun.net.httpserver.maxReqTime", "30");
        System.setProperty("sun.net.httpserver.maxRspTime", "14400");
        java.nio.file.Path configuration = Paths.get(args[0]);
        SiteConfiguration database = new SiteConfiguration(configuration);
        Settings settings = Settings.fromProperties(database.read());
        String adminToken = System.getenv("RAW_DOWNLOAD_ADMIN_TOKEN");
        if (adminToken == null) adminToken = System.getenv("RAW_DOWNLOAD_TOKEN");
        DownloadServer app = new DownloadServer(settings, adminToken, configuration, database);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            try { app.close(); }
            catch (IOException e) { System.err.println("Shutdown: " + e.getMessage()); }
        }));
        java.nio.file.Path runtime = configuration.toAbsolutePath().resolveSibling(".rail-agent-runtime.json");
        java.nio.file.Path temp = Files.createTempFile(runtime.getParent(), ".rail-runtime-", ".tmp");
        try {
            Map<String, Object> live = new HashMap<>();
            live.put("port", app.port());
            live.put("jobs", settings.jobs.toRealPath().toString());
            live.put("pid", TaskStore.processId());
            Files.write(temp, Extractor.JSON.writeValueAsBytes(live));
            Files.move(temp, runtime, java.nio.file.StandardCopyOption.ATOMIC_MOVE,
                    java.nio.file.StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            app.close();
            throw e;
        } finally {
            Files.deleteIfExists(temp);
        }
        app.start();
        System.out.println("Raw download service listening on " + settings.bind + ":" + app.port());
    }
}
