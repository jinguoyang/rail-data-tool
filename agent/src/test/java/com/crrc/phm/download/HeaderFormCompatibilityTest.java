package com.crrc.phm.download;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.file.*;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class HeaderFormCompatibilityTest {
    @Test void allDesktopFormPresetsKeepJavaDownloadSemantics() throws Exception {
        Path fixture=Paths.get("../desktop/build/header-form-validation.json");
        org.junit.jupiter.api.Assumptions.assumeTrue(Files.exists(fixture),"Run the desktop form fixture test first");
        JsonNode rows=Extractor.JSON.readTree(Files.readAllBytes(fixture));
        Path catalog = Paths.get("../desktop/header-presets.json");
        JsonNode presets = Extractor.JSON.readTree(Files.readAllBytes(catalog));
        java.util.Set<String> expectedIds = new java.util.HashSet<>();
        presets.fieldNames().forEachRemaining(expectedIds::add);
        java.util.Set<String> actualIds = new java.util.HashSet<>();
        for (JsonNode row : rows) {
            assertTrue(actualIds.add(row.path("id").asText()), "Duplicate fixture preset");
        }
        assertEquals(expectedIds, actualIds);
        for (JsonNode row:rows) {
            CustomHeader header=Extractor.JSON.treeToValue(row.get("rule"),CustomHeader.class);
            header.validate();
            String hex=row.get("raw").asText();byte[] raw=new byte[hex.length()/2];
            for (int i=0;i<raw.length;i++) raw[i]=(byte)Integer.parseInt(hex.substring(i*2,i*2+2),16);
            Header actual=header.parse(raw);JsonNode expected=row.get("expected");
            assertEquals(expected.get("vehicle").asText(),actual.vehicle,row.get("id").asText());
            assertEquals(expected.get("epoch_ms").asLong(),actual.time,row.get("id").asText());
            assertEquals(expected.get("type").asInt(),actual.type,row.get("id").asText());
            assertEquals(expected.get("order").asInt(),actual.order,row.get("id").asText());
        }
    }
    @Test void supportsLinkedIntegerWidthsAndEndian() {
        for (String encoding:new String[]{"i16le","i24be","i24le","u24le","i32le","u64be","u64le"}) {
            CustomHeader.Field field=new CustomHeader.Field();field.encoding=encoding;field.offset=0;
            byte[] bytes=new byte[field.width()];
            if (encoding.endsWith("le")) bytes[0]=21; else bytes[bytes.length-1]=21;
            assertEquals(21,field.number(bytes),encoding);
        }
        CustomHeader.Field signed=new CustomHeader.Field();signed.encoding="i24le";
        assertEquals(-2,signed.number(new byte[]{(byte)254,(byte)255,(byte)255}));
    }
}
