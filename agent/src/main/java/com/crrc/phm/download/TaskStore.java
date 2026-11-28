package com.crrc.phm.download;

import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.file.Files;
import java.nio.file.FileStore;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

public final class TaskStore implements AutoCloseable {
    private final Settings settings;
    private final Path maintenanceMarker;
    private final ConcurrentHashMap<String, ExportTask> tasks = new ConcurrentHashMap<>();
    private final ThreadPoolExecutor worker;
    private final FileChannel lockChannel;
    private final FileLock lock;
    private TaskDatabase database;
    private final java.util.Set<String> active = ConcurrentHashMap.newKeySet();
    private final java.util.Set<String> pendingFailures = new java.util.HashSet<>();
    private final java.util.Map<String, Integer> downloading = new java.util.HashMap<>();
    private final java.util.concurrent.ScheduledExecutorService cleaner = java.util.concurrent.Executors.newSingleThreadScheduledExecutor();

    public TaskStore(Settings settings) throws IOException {
        this(settings, null);
    }

    TaskStore(Settings settings, Path maintenanceMarker) throws IOException {
        this.settings = settings;
        this.maintenanceMarker = maintenanceMarker;
        JobsDirectory.verify(settings);
        Files.createDirectories(settings.jobs);
        lockChannel = FileChannel.open(settings.jobs.resolve("service.lock"), StandardOpenOption.CREATE, StandardOpenOption.WRITE);
        FileLock acquired;
        try {
            acquired = lockChannel.tryLock();
        } catch (IOException | RuntimeException e) {
            lockChannel.close();
            throw new IOException("Cannot lock jobs directory; another service may own it", e);
        }
        lock = acquired;
        if (lock == null) {
            lockChannel.close();
            throw new IOException("Another service owns this jobs directory");
        }
        worker = new ThreadPoolExecutor(1, 1, 0, TimeUnit.SECONDS, new ArrayBlockingQueue<>(settings.maxQueued));
        try (java.nio.file.DirectoryStream<Path> dirs = Files.newDirectoryStream(settings.jobs)) {
            database = new TaskDatabase(settings.jobs.resolve("tasks.sqlite"));
            for (ExportTask stored : database.load()) {
                if (stored.state.equals("DELETING")) {
                    finishDelete(stored);
                    continue;
                }
                if (!Files.exists(directory(stored)) && stored.state.equals("EXPIRED")) {
                    Files.createDirectory(directory(stored));
                }
                if (!Files.isDirectory(directory(stored)) || Files.isSymbolicLink(directory(stored))) {
                    throw new IOException("Stored task directory missing or unsafe: " + stored.id);
                }
                tasks.put(stored.id, stored);
            }
            for (Path dir : dirs) {
                if (!dir.getFileName().toString().matches("[0-9a-f-]{36}") || !Files.isDirectory(dir)) continue;
                if (Files.isSymbolicLink(dir)) throw new IOException("Task directory is a symlink");
                ExportTask task = tasks.get(dir.getFileName().toString());
                if (task == null) {
                    try (java.nio.file.DirectoryStream<Path> files = Files.newDirectoryStream(dir)) {
                        if (!files.iterator().hasNext()) continue;
                    }
                    task = Extractor.JSON.readValue(dir.resolve("task.json").toFile(), ExportTask.class);
                    database.save(task);
                }
                if (!dir.getFileName().toString().equals(task.id)) throw new IOException("Task identity mismatch");
                if (task.state.equals("RUNNING") || task.state.equals("QUEUED") || task.state.equals("CANCELLING")) {
                    task.state = "INTERRUPTED";
                    task.message = "服务重启中断了任务；可使用原条件重新提交，未完成文件不会提供下载";
                    cleanFailedOutput(dir);
                    save(task);
                }
                if ((task.state.equals("SUCCEEDED") || task.state.equals("PARTIAL")) && !task.downloadable()) {
                    task.state = "NO_MATCH";
                    task.message = "未命中报文，请调整车辆或时间条件";
                    task.outputBytes = 0;
                    task.sha256 = null;
                    Files.deleteIfExists(dir.resolve("result.zip"));
                    save(task);
                }
                if (task.downloadable() && !Files.isRegularFile(dir.resolve("result.zip"))) {
                    task.state = "FAILED";
                    task.message = "导出文件缺失，请重新提交";
                    save(task);
                }
                tasks.put(task.id, task);
            }
        } catch (IOException | RuntimeException e) {
            worker.shutdownNow();
            if (database != null) database.close();
            lock.release();
            lockChannel.close();
            throw e;
        }
        try { maintain(); }
        catch (CapacityExceeded e) {
            // Keep history and administration accessible so an operator can adjust the policy.
            System.err.println("Retention capacity reached: " + e.getMessage());
        }
        catch (IOException e) {
            worker.shutdownNow();
            cleaner.shutdownNow();
            database.close();
            lock.release();
            lockChannel.close();
            throw e;
        }
        cleaner.scheduleWithFixedDelay(() -> {
            try { maintain(); }
            catch (IOException e) { System.err.println("Retention/capacity check failed: " + e.getMessage()); }
        }, 60, 60, TimeUnit.SECONDS);
    }

    static String processId() {
        return java.lang.management.ManagementFactory.getRuntimeMXBean().getName().split("@", 2)[0];
    }

    private boolean maintenanceRequested() {
        return maintenanceMarker != null && Files.exists(maintenanceMarker, LinkOption.NOFOLLOW_LINKS);
    }

    private void requireAcceptingWork() {
        if (maintenanceRequested()) throw new IllegalStateException("Agent 正在排空任务，暂时停止接收新操作");
    }

    synchronized java.util.Map<String, Object> maintenanceStatus(String operation) throws IOException {
        if (operation == null || !operation.matches("[0-9a-f]{32}") || !maintenanceRequested()
                || !operation.equals(new String(Files.readAllBytes(maintenanceMarker), java.nio.charset.StandardCharsets.US_ASCII))) {
            throw new IllegalStateException("维护操作不存在或已变化");
        }
        java.util.Map<String, Object> status = new java.util.HashMap<>();
        status.put("jobs", settings.jobs.toRealPath().toString());
        status.put("pid", processId());
        status.put("port", settings.port);
        status.put("tasks", tasks.size());
        status.put("results", tasks.values().stream().filter(ExportTask::downloadable).count());
        status.put("busyTasks", tasks.values().stream().filter(task -> active.contains(task.id)
                || task.state.equals("QUEUED") || task.state.equals("RUNNING") || task.state.equals("CANCELLING")).count());
        status.put("downloads", downloading.values().stream().mapToInt(Integer::intValue).sum());
        return status;
    }

    public synchronized ExportTask create(Query query) throws IOException {
        requireAcceptingWork();
        query.validate(settings);
        maintain();
        if (!pendingFailures.isEmpty()) throw new IllegalStateException("任务状态暂时无法保存，请等待磁盘或数据库恢复");
        if (worker.isShutdown() || tasks.size() >= settings.maxJobs || worker.getQueue().remainingCapacity() == 0) {
            throw new IllegalStateException("任务数量达到限制，请检查待处理任务或在系统管理中调整任务记录上限");
        }
        DiskSpace disk = diskSpace();
        if (disk.blocked) throw new IllegalStateException(disk.warning);
        ExportTask task = new ExportTask();
        task.id = UUID.randomUUID().toString();
        task.created = Instant.now().toString();
        task.query = query;
        task.details = new ExportTask.Details();
        task.executionLine = query.resolveLine(settings);
        if (query.expectedProtocol != null && !query.expectedProtocol.equals(task.executionLine.protocol.sha256)) {
            throw new IllegalStateException("站点规则已变化，请刷新后重试");
        }
        task.details.protocol = task.executionLine == null ? null : task.executionLine.protocol;
        Files.createDirectory(directory(task));
        try { save(task); }
        catch (IOException e) {
            try { Files.deleteIfExists(directory(task)); }
            catch (IOException cleanup) { e.addSuppressed(cleanup); }
            throw e;
        }
        tasks.put(task.id, task);
        try {
            worker.execute(() -> execute(task));
        } catch (java.util.concurrent.RejectedExecutionException e) {
            task.state = "FAILED";
            task.message = "服务正在停止或任务队列已满，请稍后重新提交";
            save(task);
        }
        return task;
    }

    private void execute(ExportTask task) {
        active.add(task.id);
        try {
            if (task.cancelRequested) throw new CancellationException();
            task.state = "RUNNING";
            save(task);
            new Extractor(settings, this::maintain).run(task, directory(task), () -> save(task));
            task.finished = Instant.now().toString();
            save(task);
        } catch (CancellationException e) {
            task.state = "CANCELLED";
            task.message = "任务已取消";
            persistFailure(task);
        } catch (Exception e) {
            task.state = "FAILED";
            if (e instanceof Extractor.SourceChanged || e instanceof Extractor.SourceMissing) {
                task.details.reason = e instanceof Extractor.SourceChanged ? "SOURCE_CHANGED" : "SOURCE_MISSING";
                task.message = e.getMessage();
            } else if (diskFailure(e)) {
                task.details.reason = "DISK_SPACE";
                task.message = "导出磁盘空间不足，任务已停止。释放空间后可使用原条件重新提交";
            } else {
                task.message = "提取失败：" + e.getClass().getSimpleName() + ": " + String.valueOf(e.getMessage());
            }
            persistFailure(task);
        } finally {
            try { cleanScratch(directory(task)); }
            catch (IOException e) { System.err.println("Could not remove task scratch: " + task.id + ": " + e.getMessage()); }
            active.remove(task.id);
            try { maintain(); }
            catch (IOException e) { System.err.println("Retention/capacity check failed: " + e.getMessage()); }
        }
    }

    private boolean diskFailure(Exception error) {
        for (Throwable cause = error; cause != null; cause = cause.getCause()) {
            String reason = String.valueOf(cause.getMessage()).toLowerCase(java.util.Locale.ROOT);
            if (cause instanceof Extractor.InsufficientSpace || reason.contains("no space left")
                    || reason.contains("disk full") || reason.contains("not enough space") || reason.contains("磁盘空间不足")) return true;
        }
        try { return diskSpace().blocked; }
        catch (IOException e) { return false; }
    }

    private synchronized void persistFailure(ExportTask task) {
        task.finished = Instant.now().toString();
        task.outputBytes = 0;
        task.sha256 = null;
        try { cleanFailedOutput(directory(task)); }
        catch (IOException e) { System.err.println("Could not remove failed output: " + task.id + ": " + e.getMessage()); }
        try { save(task); }
        catch (IOException e) {
            pendingFailures.add(task.id);
            System.err.println("Task state will be saved after storage recovers: " + task.id);
        }
    }

    public synchronized void cancel(String id) throws IOException {
        ExportTask task = get(id);
        if (task.state.equals("QUEUED") || task.state.equals("RUNNING")) {
            task.cancelRequested = true;
            task.message = "正在取消，等待当前文件读取返回";
            save(task);
        }
    }

    public ExportTask get(String id) {
        ExportTask task = tasks.get(id);
        if (task == null) throw new IllegalArgumentException("任务不存在");
        return task;
    }

    public List<ExportTask> list() {
        List<ExportTask> result = new ArrayList<>(tasks.values());
        result.sort(Comparator.comparing((ExportTask t) -> t.created).reversed());
        return result;
    }

    public MapPage page(java.util.Map<String, String> query) {
        int requested = Integer.parseInt(query.getOrDefault("page", "1"));
        int size = Integer.parseInt(query.getOrDefault("pageSize", "20"));
        if (requested < 1 || size < 1 || size > 100) throw new IllegalArgumentException("分页参数无效");
        String keyword = query.getOrDefault("q", "").trim().toLowerCase(java.util.Locale.ROOT);
        if (keyword.length() > 200) throw new IllegalArgumentException("检索关键字过长");
        List<ExportTask> selected = new ArrayList<>();
        for (ExportTask task : list()) {
            if (task.state.equals("DELETING")) continue;
            if (!query.getOrDefault("line", "").isEmpty() && !task.query.line.equals(query.get("line"))) continue;
            if (!query.getOrDefault("state", "").isEmpty() && !task.state.equals(query.get("state"))) continue;
            if (!query.getOrDefault("format", "").isEmpty() && !task.query.format.equals(query.get("format"))) continue;
            String vehicles = task.query.allVehicles() ? "全部车辆" : String.join(", ", task.query.vehicles);
            String searchable = task.id + " " + task.query.line + " " + vehicles + " " + task.query.start + " " + task.query.end + " " + task.message;
            if (!searchable.toLowerCase(java.util.Locale.ROOT).contains(keyword)) continue;
            selected.add(task);
        }
        MapPage result = new MapPage();
        result.total = selected.size();
        result.pages = Math.max(1, (result.total + size - 1) / size);
        result.page = Math.min(requested, result.pages);
        result.pageSize = size;
        int from = (result.page - 1) * size;
        result.items = new ArrayList<>(selected.subList(from, Math.min(from + size, result.total)));
        return result;
    }

    public static final class MapPage {
        public int total;
        public int page;
        public int pages;
        public int pageSize;
        public List<ExportTask> items;
    }

    private static final String[] OWNED_FILES = {"task.json", "task.json.tmp", "result.zip", "result.zip.part", "complete.zip.part",
            "records.parquet", ".records.parquet.crc", "index.csv", "errors.csv", "sources.json", "manifest.json"};

    public synchronized void delete(String id) throws IOException {
        requireAcceptingWork();
        ExportTask task = get(id);
        if (protectedTask(task)) throw new IllegalStateException("任务正在运行、排队或下载，请先取消任务或等待下载结束");
        verifyDeleteDirectory(directory(task));
        task.state = "DELETING";
        task.message = "正在删除任务和导出文件";
        save(task);
        finishDelete(task);
    }

    private void verifyDeleteDirectory(Path dir) throws IOException {
        if (Files.isSymbolicLink(dir)) throw new IOException("Refusing to delete a symlink task directory");
        if (!Files.exists(dir)) return;
        try (java.nio.file.DirectoryStream<Path> files = Files.newDirectoryStream(dir)) {
            for (Path file : files) {
                if (Files.isSymbolicLink(file) || Files.isDirectory(file)
                        || !java.util.Arrays.asList(OWNED_FILES).contains(file.getFileName().toString())) {
                    throw new IOException("Task directory contains an unknown file; deletion refused");
                }
            }
        }
    }

    private void finishDelete(ExportTask task) throws IOException {
        Path dir = directory(task);
        verifyDeleteDirectory(dir);
        for (String name : OWNED_FILES) Files.deleteIfExists(dir.resolve(name));
        Files.deleteIfExists(dir);
        database.deleteTask(task.id);
        tasks.remove(task.id);
    }

    public Path directory(ExportTask task) { return settings.jobs.resolve(task.id); }

    public synchronized void beginDownload(ExportTask task) throws IOException {
        requireAcceptingWork();
        maintain();
        if (!task.downloadable() || !Files.isRegularFile(result(task), LinkOption.NOFOLLOW_LINKS)) {
            throw new IllegalStateException("结果已过期或不可下载，请重新提交");
        }
        downloading.merge(task.id, 1, Integer::sum);
    }

    public synchronized void endDownload(ExportTask task) {
        downloading.computeIfPresent(task.id, (id, n) -> n == 1 ? null : n - 1);
    }

    private boolean protectedTask(ExportTask task) {
        return active.contains(task.id) || pendingFailures.contains(task.id) || downloading.containsKey(task.id)
                || task.state.equals("QUEUED") || task.state.equals("RUNNING") || task.state.equals("CANCELLING");
    }

    /** Count all files in known task directories; never follow symlinks or remove arbitrary user files. */
    private long bytes(ExportTask task) throws IOException {
        Path dir = directory(task);
        if (Files.isSymbolicLink(dir)) throw new IOException("Task directory is a symlink: " + task.id);
        long total = 0;
        try (java.nio.file.DirectoryStream<Path> files = Files.newDirectoryStream(dir)) {
            for (Path f : files) {
                if (Files.isSymbolicLink(f) || Files.isDirectory(f)) throw new IOException("Unexpected task directory entry: " + task.id);
                try { total = Math.addExact(total, Files.size(f)); }
                catch (java.nio.file.NoSuchFileException ignored) { /* worker completed a temp file */ }
            }
        }
        return total;
    }

    private void expire(ExportTask task, String reason) throws IOException {
        if (protectedTask(task)) return;
        if (Files.isSymbolicLink(directory(task))) throw new IOException("Unsafe task directory");
        task.state = "EXPIRING";
        task.message = reason;
        save(task);
        for (String name : new String[]{"result.zip", "result.zip.part", "complete.zip.part", "records.parquet",
                ".records.parquet.crc", "index.csv", "errors.csv", "sources.json", "manifest.json"}) {
            Files.deleteIfExists(directory(task).resolve(name));
        }
        task.state = "EXPIRED";
        task.message = reason + "，可使用原条件重新提交";
        save(task);
    }

    private Path result(ExportTask task) { return directory(task).resolve("result.zip"); }

    synchronized void deleteResult(String id) throws IOException {
        requireAcceptingWork();
        ExportTask task = get(id);
        if (protectedTask(task)) throw new IllegalStateException("结果正在生成或下载，请稍后重试");
        if (task.state.equals("EXPIRED")) return;
        if (!task.downloadable() || !Files.isRegularFile(result(task), LinkOption.NOFOLLOW_LINKS)) {
            throw new IllegalStateException("此任务无可删除的导出结果");
        }
        expire(task, "结果已手动删除");
    }

    synchronized TaskCleanup oldTasks(boolean delete) {
        Instant cutoff = Instant.now().minusSeconds(30 * 86400L);
        TaskCleanup cleanup = new TaskCleanup();
        for (ExportTask task : list()) {
            if (!Instant.parse(task.created).isBefore(cutoff) || "DELETING".equals(task.state)) continue;
            if (protectedTask(task)) {
                cleanup.inUse++;
                continue;
            }
            cleanup.eligible++;
            if (!delete) continue;
            try {
                delete(task.id);
                cleanup.removed++;
            } catch (IOException e) {
                cleanup.failures.add(task.id);
                System.err.println("Could not clean old task " + task.id + ": " + e.getMessage());
            }
        }
        return cleanup;
    }

    public static final class TaskCleanup {
        public int eligible, inUse, removed;
        public List<String> failures = new ArrayList<>();
    }

    synchronized ResultInventory results() throws IOException {
        ResultInventory inventory = new ResultInventory();
        inventory.directory = settings.jobs.toString();
        inventory.disk = diskSpace();
        inventory.retentionDays = settings.retentionDays;
        inventory.retentionBytes = settings.retentionBytes;
        for (ExportTask task : list()) {
            if (Files.isSymbolicLink(directory(task))) throw new IOException("Unsafe task directory");
            Path file = result(task);
            if (!task.downloadable() || !Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) continue;
            long size = Files.size(file);
            boolean locked = protectedTask(task);
            MapResult fileInfo = new MapResult();
            fileInfo.id = task.id;
            fileInfo.line = task.query.line;
            fileInfo.name = task.downloadName();
            fileInfo.finished = resultTime(task).toString();
            fileInfo.bytes = size;
            fileInfo.locked = locked;
            fileInfo.file = task.id + "/result.zip";
            inventory.items.add(fileInfo);
            inventory.bytes += size;
        }
        return inventory;
    }

    DiskSpace diskSpace() throws IOException {
        FileStore disk = Files.getFileStore(settings.jobs);
        return diskSpace(settings, disk.getTotalSpace(), disk.getUsableSpace());
    }

    static DiskSpace diskSpace(Settings settings, long total, long usable) {
        DiskSpace result = new DiskSpace();
        result.usable = usable;
        result.total = total;
        result.usablePercent = total > 0 ? 100.0 * usable / total : 0;
        result.minimum = settings.minFreeBytes;
        result.warningFreePercent = settings.warningFreePercent;
        result.warningFreeBytes = settings.warningFreeBytes;
        result.blocked = DiskSpace.belowReserve(usable, settings.minFreeBytes);
        if (result.blocked) result.warning = "导出磁盘空间低于安全余量，已暂停提交新任务";
        else {
            boolean belowPercent = settings.warningFreePercent > 0 && total > 0 && result.usablePercent < settings.warningFreePercent;
            boolean belowBytes = settings.warningFreeBytes > 0 && usable < settings.warningFreeBytes;
            if (belowPercent || belowBytes) result.warning = "导出磁盘可用空间低于告警阈值"
                    + (belowPercent ? "（" + settings.warningFreePercent + "%）" : "")
                    + (belowBytes ? "（" + java.math.BigDecimal.valueOf(settings.warningFreeBytes, 9).stripTrailingZeros().toPlainString() + " GB）" : "");
        }
        return result;
    }

    public static final class DiskSpace {
        public long usable, total, minimum;
        public double usablePercent;
        public int warningFreePercent;
        public long warningFreeBytes;
        public boolean blocked;
        public String warning;

        static boolean belowReserve(long usable, long minimum) { return usable == 0 || usable < minimum; }
    }

    public static final class ResultInventory {
        public String directory;
        public DiskSpace disk;
        public List<MapResult> items = new ArrayList<>();
        public long bytes, retentionBytes;
        public int retentionDays;
    }

    public static final class MapResult {
        public String id, line, name, finished, file;
        public long bytes;
        public boolean locked;
    }

    private static Instant resultTime(ExportTask task) {
        return Instant.parse(task.finished == null ? task.created : task.finished);
    }

    synchronized void maintain() throws IOException {
        if (maintenanceRequested()) return;
        java.util.Iterator<String> failures = pendingFailures.iterator();
        while (failures.hasNext()) {
            ExportTask failure = tasks.get(failures.next());
            if (failure != null) save(failure);
            failures.remove();
        }
        List<ExportTask> ordered = new ArrayList<>(tasks.values());
        ordered.sort(Comparator.comparing(t -> t.finished == null ? t.created : t.finished));
        Instant cutoff = Instant.now().minusSeconds(settings.retentionDays * 86400L);
        long total = 0;
        for (String name : new String[]{"tasks.sqlite", "tasks.sqlite-wal", "tasks.sqlite-shm"}) {
            Path databaseFile = settings.jobs.resolve(name);
            try { if (Files.exists(databaseFile)) total += Files.size(databaseFile); }
            catch (java.nio.file.NoSuchFileException ignored) { }
        }
        for (ExportTask task : ordered) {
            if (task.state.equals("DELETING")) { finishDelete(task); continue; }
            if (task.state.equals("EXPIRING")) {
                String reason = task.message;
                expire(task, reason == null || reason.startsWith("正在") ? "结果已按保留策略清理" : reason);
            }
            if (!protectedTask(task) && task.downloadable() && resultTime(task).isBefore(cutoff)) expire(task, "结果已超过保留天数");
            total = Math.addExact(total, bytes(task));
        }
        for (ExportTask task : ordered) {
            if (total <= settings.retentionBytes) break;
            if (!tasks.containsKey(task.id) || protectedTask(task) || !task.downloadable()) continue;
            long before = bytes(task);
            expire(task, "结果已按容量限制清理");
            total -= before - bytes(task);
        }
        if (total > settings.retentionBytes) throw new CapacityExceeded();
    }

    static final class CapacityExceeded extends IOException {
        CapacityExceeded() { super("任务目录达到总容量限制，请检查保留容量或稍后重试"); }
    }

    private synchronized void save(ExportTask task) throws IOException {
        database.save(task);
    }

    private static void cleanScratch(Path dir) throws IOException {
        // Only our own fixed filenames. Never traverse or remove source/data directories.
        for (String name : new String[]{"result.zip.part", "complete.zip.part", "records.parquet", ".records.parquet.crc"}) {
            Files.deleteIfExists(dir.resolve(name));
        }
    }

    private static void cleanFailedOutput(Path dir) throws IOException {
        cleanScratch(dir);
        for (String name : new String[]{"result.zip", "index.csv", "errors.csv", "sources.json", "manifest.json"}) {
            Files.deleteIfExists(dir.resolve(name));
        }
    }

    @Override
    public void close() throws IOException {
        cleaner.shutdownNow();
        worker.shutdownNow();
        try {
            if (!cleaner.awaitTermination(10, TimeUnit.SECONDS)) throw new IOException("Retention worker has not stopped");
            if (!worker.awaitTermination(70, TimeUnit.SECONDS)) {
                throw new IOException("Worker has not stopped; retaining job lock until process exit");
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException(e);
        }
        database.close();
        lock.release();
        lockChannel.close();
    }
}
