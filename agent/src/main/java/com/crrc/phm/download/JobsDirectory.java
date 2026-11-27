package com.crrc.phm.download;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.FileStore;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.UUID;

final class JobsDirectory {
    private static final String ID_FILE = ".raw-download-directory-id";

    static final class Check {
        public String source, destination, filesystem;
        public boolean migrationRequired, ready, sameFilesystem;
        public long sourceBytes, targetUsableBytes, remainingBytes, minimumBytes;
    }

    static Check check(Path active, String requested, long minimum) throws IOException {
        if (requested == null || requested.trim().isEmpty() || minimum < 0) throw new IllegalArgumentException("请输入目标目录和有效的安全余量");
        Path target = Paths.get(requested.trim());
        if (!target.isAbsolute()) throw new IllegalArgumentException("导出目录必须是服务器上的绝对路径");
        target = target.normalize();
        Check check = new Check();
        check.destination = target.toString();
        check.minimumBytes = minimum;
        Path source = active.toRealPath();
        check.source = source.toString();
        check.migrationRequired = !source.equals(target);
        if (check.migrationRequired && (source.startsWith(target) || target.startsWith(source))) {
            throw new IllegalArgumentException("源目录和目标目录不能互相包含");
        }
        Path anchor = target;
        while (!Files.exists(anchor, LinkOption.NOFOLLOW_LINKS)) anchor = anchor.getParent();
        if (!Files.isDirectory(anchor, LinkOption.NOFOLLOW_LINKS) || !anchor.toRealPath().equals(anchor)) {
            throw new IllegalArgumentException("目标目录或其上级必须是可进入、可写的真实目录");
        }
        FileStore disk = Files.getFileStore(anchor);
        if (disk.supportsFileAttributeView("posix")) {
            if (!Files.isWritable(anchor) || !Files.isExecutable(anchor)) {
                throw new IllegalArgumentException("目标目录或其上级必须可进入、可写");
            }
        } else {
            // The JDK permission query can disagree with file creation on Windows redirected volumes.
            Path probe = Files.createTempFile(anchor, ".rail-directory-check-", ".tmp");
            Files.delete(probe);
        }
        if (check.migrationRequired && target.equals(anchor)) {
            try (DirectoryStream<Path> contents = Files.newDirectoryStream(target)) {
                if (contents.iterator().hasNext()) throw new IllegalArgumentException("目标目录须为空，避免覆盖其他任务或文件");
            }
        }
        check.filesystem = disk.name();
        check.sameFilesystem = disk.equals(Files.getFileStore(source));
        check.targetUsableBytes = disk.getUsableSpace();
        if (check.migrationRequired) check.sourceBytes = directorySize(source);
        check.remainingBytes = check.targetUsableBytes - check.sourceBytes;
        check.ready = !TaskStore.DiskSpace.belowReserve(check.remainingBytes, minimum);
        return check;
    }

    private static long directorySize(Path source) throws IOException {
        final long[] bytes = {0};
        Files.walkFileTree(source, new SimpleFileVisitor<Path>() {
            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) {
                if (!attrs.isRegularFile()) throw new IllegalArgumentException("当前结果目录包含符号链接或特殊文件");
                bytes[0] = Math.addExact(bytes[0], attrs.size());
                return FileVisitResult.CONTINUE;
            }
            @Override public FileVisitResult visitFileFailed(Path file, IOException error) throws IOException {
                if (error instanceof java.nio.file.NoSuchFileException) return FileVisitResult.CONTINUE;
                throw error;
            }
        });
        return bytes[0];
    }

    static String ensureIdentity(Path active) throws IOException {
        Path marker = active.resolve(ID_FILE);
        if (!Files.exists(marker, LinkOption.NOFOLLOW_LINKS)) {
            Files.write(marker, UUID.randomUUID().toString().getBytes(StandardCharsets.US_ASCII), StandardOpenOption.CREATE_NEW);
        }
        return identity(marker);
    }

    static void verify(Settings settings) throws IOException {
        if (settings.jobsIdentity == null) return;
        try {
            Path database = settings.jobs.resolve("tasks.sqlite");
            if (settings.jobsIdentity.equals(identity(settings.jobs.resolve(ID_FILE)))
                    && Files.isRegularFile(database, LinkOption.NOFOLLOW_LINKS) && Files.size(database) > 0) return;
        } catch (IOException e) {
            throw new IOException("导出目录迁移未完成：请在停服后完整复制原任务目录", e);
        }
        throw new IOException("导出目录迁移未完成：目录标识或 tasks.sqlite 不匹配");
    }

    private static String identity(Path marker) throws IOException {
        if (!Files.isRegularFile(marker, LinkOption.NOFOLLOW_LINKS) || Files.size(marker) != 36) {
            throw new IOException("导出目录标识缺失或无效");
        }
        String value = new String(Files.readAllBytes(marker), StandardCharsets.US_ASCII);
        if (!value.matches("[0-9a-f-]{36}")) throw new IOException("导出目录标识无效");
        return value;
    }

    private JobsDirectory() { }
}
