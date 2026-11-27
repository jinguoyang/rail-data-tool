package com.crrc.phm.download;

import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import static org.junit.jupiter.api.Assertions.*;

class DirectoryBrowserHealthTest {
    @TempDir Path temp;
    @Test void probesConfiguredRootWithoutLines() throws Exception {
        Settings settings=new Settings();
        settings.hadoop.set("fs.file.impl","org.apache.hadoop.fs.RawLocalFileSystem");
        settings.browseRoot=temp.toUri().toString();
        assertTrue(settings.lines.isEmpty());
        assertDoesNotThrow(()->DirectoryBrowser.probe(settings,null));
    }
    @Test void rejectsFileInsteadOfRootDirectory() throws Exception {
        Settings settings=new Settings();
        settings.hadoop.set("fs.file.impl","org.apache.hadoop.fs.RawLocalFileSystem");
        settings.browseRoot=Files.createFile(temp.resolve("file")).toUri().toString();
        assertThrows(IllegalArgumentException.class,()->DirectoryBrowser.probe(settings,null));
    }
}
