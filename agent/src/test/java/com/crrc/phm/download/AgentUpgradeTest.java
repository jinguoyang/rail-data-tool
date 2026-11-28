package com.crrc.phm.download;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.zip.*;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import static org.junit.jupiter.api.Assertions.*;

/**
 * Verify program-only upgrade staging and exact service-state rollback.
 * @author Jin GuoYang
 * @since 2026/11/28
 */
class AgentUpgradeTest {
    @TempDir Path temp;
    private Path archive(String extra) throws Exception {
        Path zip=temp.resolve("package.zip");
        try(ZipOutputStream out=new ZipOutputStream(Files.newOutputStream(zip))) {
            String[][] entries={{"rail-data-agent-2.1.23.jar","new jar"},{"start.sh","java -jar rail-data-agent-2.1.23.jar"},{"lib/dependency.jar","new dependency"},{"config.example.properties","example"}};
            for(String[] entry:entries){out.putNextEntry(new ZipEntry(entry[0]));out.write(entry[1].getBytes(StandardCharsets.UTF_8));out.closeEntry();}
            if(extra!=null){out.putNextEntry(new ZipEntry(extra));out.write(1);out.closeEntry();}
        }
        return zip;
    }
    @Test void updatesProgramsWithoutOverwritingSettingsTasksOrResultsAndCanRollBack() throws Exception {
        Path root=Files.createDirectory(temp.resolve("agent")).toRealPath();
        Files.createDirectory(root.resolve("lib"));Files.createDirectory(root.resolve("jobs"));
        Files.write(root.resolve("start.sh"),"old script".getBytes(StandardCharsets.UTF_8));
        Files.write(root.resolve("lib/dependency.jar"),new byte[]{2});
        Files.write(root.resolve("config.properties"),new byte[]{3});
        Files.write(root.resolve("agent.env"),new byte[]{4});
        Files.write(root.resolve("jobs/tasks.sqlite"),new byte[]{5});
        Files.write(root.resolve("jobs/result.zip"),new byte[]{6});
        AgentUpgrade upgrade=new AgentUpgrade(root,archive(null));assertEquals("2.1.23",upgrade.version);
        for(String name:new String[]{"config.properties","agent.env","jobs/tasks.sqlite","absent.sqlite"})upgrade.snapshot(root.resolve(name));
        upgrade.apply();
        assertEquals("new jar",new String(Files.readAllBytes(root.resolve("rail-data-agent-2.1.23.jar")),StandardCharsets.UTF_8));
        assertArrayEquals(new byte[]{3},Files.readAllBytes(root.resolve("config.properties")));
        assertArrayEquals(new byte[]{5},Files.readAllBytes(root.resolve("jobs/tasks.sqlite")));
        assertArrayEquals(new byte[]{6},Files.readAllBytes(root.resolve("jobs/result.zip")));
        Files.write(root.resolve("jobs/tasks.sqlite"),new byte[]{9});Files.write(root.resolve("absent.sqlite"),new byte[]{9});
        upgrade.rollback();
        assertEquals("old script",new String(Files.readAllBytes(root.resolve("start.sh")),StandardCharsets.UTF_8));
        assertArrayEquals(new byte[]{2},Files.readAllBytes(root.resolve("lib/dependency.jar")));
        assertArrayEquals(new byte[]{4},Files.readAllBytes(root.resolve("agent.env")));
        assertArrayEquals(new byte[]{5},Files.readAllBytes(root.resolve("jobs/tasks.sqlite")));
        assertArrayEquals(new byte[]{6},Files.readAllBytes(root.resolve("jobs/result.zip")));
        assertFalse(Files.exists(root.resolve("rail-data-agent-2.1.23.jar")));
        assertFalse(Files.exists(root.resolve(".rail-java-install.json")));
        assertFalse(Files.exists(root.resolve("absent.sqlite")));
    }
    @Test void rejectsTraversalAndConfigurationOverwritesBeforeChangingPrograms() throws Exception {
        Path root=Files.createDirectory(temp.resolve("agent")).toRealPath();
        for(String extra:new String[]{"../escape","/absolute","config.properties","agent.env","jobs/tasks.sqlite"}){
            assertThrows(IOException.class,()->new AgentUpgrade(root,archive(extra)));
            assertFalse(Files.exists(root.resolve("start.sh")));
        }
    }
    @Test void comparesVersionsNumericallyWithoutDowngrading() throws Exception {
        assertTrue(AgentManager.compareVersions("2.1.23","2.1.9")>0);
        assertTrue(AgentManager.compareVersions("2.2.0","2.1.23")>0);
        assertEquals(0,AgentManager.compareVersions("2.1.23","2.1.23"));
        assertThrows(IOException.class,()->AgentManager.compareVersions("unknown","2.1.23"));
    }
}
