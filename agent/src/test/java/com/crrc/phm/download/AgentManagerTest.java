package com.crrc.phm.download;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class AgentManagerTest {
    @Test void readsOldSystemdPropertyOutput() {
        assertEquals("/data/tools/raw-data-agent",
                AgentManager.systemProperty("WorkingDirectory=/data/tools/raw-data-agent\n","WorkingDirectory"));
        assertEquals("active",AgentManager.systemProperty("ActiveState=active\r\n","ActiveState"));
        assertEquals("a=b",AgentManager.systemProperty("Other=x\nValue=a=b\n","Value"));
        assertEquals("",AgentManager.systemProperty("WorkingDirectory=\n","WorkingDirectory"));
    }
    @Test void writesSystemdJavaEnvironment() throws Exception {
        assertEquals("[Service]\nEnvironment=\"JAVA_HOME=/usr/java/jdk 8\"\n",
                AgentManager.javaEnvironment("/usr/java/jdk 8"));
        assertThrows(java.io.IOException.class,()->AgentManager.javaEnvironment("/bad\npath"));
    }
    @Test void changesPortAndPreservesOtherProperties(@org.junit.jupiter.api.io.TempDir java.nio.file.Path temp) throws Exception {
        java.nio.file.Path file=temp.resolve("config.properties");
        java.nio.file.Files.write(file,"http.port=8099\njobs.directory=/data/jobs\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        AgentManager.writePort(file,8100);
        java.util.Properties values=new java.util.Properties();
        try (java.io.Reader reader=java.nio.file.Files.newBufferedReader(file)) { values.load(reader); }
        assertEquals("8100",values.getProperty("http.port"));
        assertEquals("/data/jobs",values.getProperty("jobs.directory"));
        assertThrows(java.io.IOException.class,()->AgentManager.writePort(file,0));
    }
    @Test void removesOnlyVerifiedJobsAndEmptyDirectories(@org.junit.jupiter.api.io.TempDir java.nio.file.Path temp) throws Exception {
        java.nio.file.Path jobs=java.nio.file.Files.createDirectory(temp.resolve("jobs"));
        String identity="12345678-1234-1234-1234-123456789abc";
        java.nio.file.Files.write(jobs.resolve(".raw-download-directory-id"),identity.getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        java.nio.file.Files.write(jobs.resolve("tasks.sqlite"),new byte[]{1,2,3});
        java.nio.file.Files.createDirectories(jobs.resolve("empty"));
        assertEquals(identity,AgentManager.jobsIdentity(jobs,identity));
        assertThrows(java.io.IOException.class,()->AgentManager.jobsIdentity(jobs,"87654321-1234-1234-1234-123456789abc"));
        java.util.Map<String,String> entries=new java.util.LinkedHashMap<>();
        AgentManager.addJobsFiles(entries,jobs);
        assertEquals("runtime",entries.get(jobs.resolve("tasks.sqlite").toString()));
        assertEquals(AgentManager.fileDigest(jobs.resolve(".raw-download-directory-id")),entries.get(jobs.resolve(".raw-download-directory-id").toString()));
        AgentManager.removeEmptyDirectories(jobs);
        assertEquals(false,java.nio.file.Files.exists(jobs.resolve("empty")));
        assertEquals(true,java.nio.file.Files.exists(jobs.resolve("tasks.sqlite")));
        java.nio.file.Files.delete(jobs.resolve("tasks.sqlite"));
        java.nio.file.Files.delete(jobs.resolve(".raw-download-directory-id"));
        AgentManager.removeEmptyDirectories(jobs);
        assertEquals(false,java.nio.file.Files.exists(jobs));
    }
    @Test void unmarkedDirectoryCannotBeClaimed(@org.junit.jupiter.api.io.TempDir java.nio.file.Path temp) throws Exception {
        assertEquals(null,AgentManager.jobsIdentity(temp,null));
    }
    @Test void normalizesWindowsShellScript(@org.junit.jupiter.api.io.TempDir java.nio.file.Path temp) throws Exception {
        java.nio.file.Path script=temp.resolve("start.sh");
        java.nio.file.Files.write(script,"#!/bin/bash\r\nset -euo pipefail\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        AgentManager.normalizeShellScript(script);
        assertEquals("#!/bin/bash\nset -euo pipefail\n",new String(java.nio.file.Files.readAllBytes(script),java.nio.charset.StandardCharsets.UTF_8));
    }
}
