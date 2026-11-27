package com.crrc.phm.download;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class AgentManagerTest {
    @Test void readsOldSystemdPropertyOutput() {
        assertEquals("/data/tools/raw-data-agent",
                AgentManager.systemProperty("WorkingDirectory=/data/tools/raw-data-agent\n","WorkingDirectory"));
        assertEquals("active",AgentManager.systemProperty("ActiveState=active\r\n","ActiveState"));
        assertEquals("a=b",AgentManager.systemProperty("Other=x\nValue=a=b\n","Value"));
        assertEquals("",AgentManager.systemProperty("WorkingDirectory=\n","WorkingDirectory"));
    }
}
