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
}
