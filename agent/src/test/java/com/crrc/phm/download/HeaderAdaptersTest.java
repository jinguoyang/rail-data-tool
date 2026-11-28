package com.crrc.phm.download;

import org.junit.jupiter.api.Test;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.io.InputStreamReader;
import java.time.Instant;
import java.util.Arrays;
import java.util.Locale;
import java.util.Properties;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.*;

class HeaderAdaptersTest {
    private static final int SECONDS = (int) Instant.parse("2026-11-12T00:00:00Z").getEpochSecond();
    private static final Settings PRESETS = loadPresets();

    private static Settings loadPresets() {
        Properties p = new Properties();
        try (InputStreamReader reader = new InputStreamReader(HeaderAdaptersTest.class
                .getResourceAsStream("/header-presets.properties"), StandardCharsets.UTF_8)) {
            p.load(reader);
            p.setProperty("hdfs.browse.root", "/backup");
            p.setProperty("lines", Arrays.stream(Header.Parser.values()).map(parser -> parser.name().toLowerCase(Locale.ROOT))
                    .peek(id -> {
                        assertNotNull(p.getProperty("preset." + id), id);
                        p.setProperty("line." + id + ".parser", "shared:" + p.getProperty("preset." + id));
                    }).collect(Collectors.joining(",")));
            return Settings.fromProperties(p);
        } catch (java.io.IOException e) {
            throw new AssertionError(e);
        }
    }

    @Test void remainingBuiltInsMatchTheEditablePresets() {
        byte[] line5 = head(20);
        line5[4] = 4;
        line5[5] = 5;
        ByteBuffer.wrap(line5).putShort(10, (short) 21).putInt(12, SECONDS + 28800).putShort(16, (short) 123);
        checkFields("suzhou5", line5, "21", 123, 7, 2);
        byte[] line6 = Arrays.copyOf(line5, 26);
        line6[5] = 6;
        ByteBuffer.wrap(line6).putInt(12, SECONDS);
        check("suzhou6", line6, "21", 123, 7, 2);
        byte[] shenzhen12 = aa(33, 12);
        date(shenzhen12, 18);
        shenzhen12[4] = 1;
        shenzhen12[5] = 4;
        shenzhen12[24] = 1;
        shenzhen12[25] = 23;
        check("shenzhen12", shenzhen12, "042", 123, 260, 1);
        assertSame(PRESETS.lines.get("suzhous1").customHeader, PRESETS.lines.get("guiyang2").customHeader);
        assertSame(PRESETS.lines.get("suzhous1").customHeader, PRESETS.lines.get("suzhou5").customHeader);
        assertSame(PRESETS.lines.get("hangzhou6").customHeader, PRESETS.lines.get("hangquick").customHeader);
        assertEquals(17, PRESETS.protocols.size());
    }

    @Test void suzhouVariantsReadTheirOwnTrainWidthsAndPacketNumbers() {
        byte[] data = head(19);
        ByteBuffer.wrap(data).putShort(9, (short) 261).putInt(11, SECONDS)
                .putShort(15, (short) 123).putShort(17, (short) 258);
        check("suzhou3", data, "1", 123, 7, 258);
        check("suzhou4", data, "261", 123, 7, 258);
        check("suzhou8", Arrays.copyOf(data, 17), "1", 123, 7, 1);
    }

    @Test void epochLayoutsApplyOnlyTheirOwnTimeAdjustment() {
        byte[] data = head(20);
        ByteBuffer.wrap(data).putShort(10, (short) 21).putInt(12, SECONDS + 28800).putShort(16, (short) 123);
        for (String parser : Arrays.asList("suzhous1", "guiyang2", "suzhou5")) {
            checkConfiguredFields(parser, data, "21", 123, 7, 2);
            assertEquals("21",PRESETS.lines.get(parser).parse(Arrays.copyOf(data,19)).vehicle);
        }
        check("hangzhou", data, "21", 123, 7, 2);
        ByteBuffer.wrap(data).putInt(12, SECONDS);
        check("hangzhou5", data, "21", 123, 7, 2);
    }

    @Test void calendarLayoutsReadBinaryAndDecimalMillisecondsAndDoorFields() {
        byte[] data = head(20);
        ByteBuffer.wrap(data).putShort(10, (short) 21).putShort(18, (short) 123);
        date(data, 12);
        check("guiyang3", data, "21", 123, 7, 2);
        data[18] = 1;
        data[19] = 23;
        check("shaoxing2", data, "21", 123, 7, 2);
        byte[] door = head(988);
        date(door, 980);
        door[986] = 123;
        door[987] = 21;
        check("guiyang2door", door, "21", 123, 7, 2);
        assertThrows(IllegalArgumentException.class, () -> Header.parse("guiyang2door", data));
    }

    @Test void hangzhouLayoutsKeepIndependentFieldOffsets() {
        byte[] line3 = aa(26, 12);
        date(line3, 18);
        line3[5] = 9;
        line3[24] = 1;
        line3[25] = 2;
        check("hangzhou3", line3, "042", 12, 9, 0);
        byte[] line4 = new byte[27];
        ByteBuffer.wrap(line4).putShort(6, (short) 258).putInt(14, 42001);
        date(line4, 20);
        check("hangzhou4", line4, "42001", 0, 0, 258);
        byte[] line6 = aa(23, 9);
        date(line6, 15);
        line6[21] = 1;
        line6[22] = 2;
        checkFields("hangzhou6", line6, "042", 102, 0, 0);
        check("hangquick", line6, "042", 102, 0, 0);
        line6[10] = line6[11] = ' ';
        assertEquals("0",PRESETS.lines.get("hangzhou6").parse(line6).vehicle);
    }

    @Test void shenzhenAndWuxiReadPacketVariantsAndRejectMalformedHeaders() {
        byte[] line3 = aa(34, 18);
        date(line3, 24);
        line3[5] = 9;
        line3[10] = 3;
        line3[30] = 1;
        line3[31] = 23;
        check("shenzhen3", line3, "042", 123, 9, 3);
        line3[0] = 0;
        assertThrows(IllegalArgumentException.class, () -> Header.parse("shenzhen3", line3));
        byte[] line6 = aa(35, 12);
        date(line6, 28);
        line6[34] = 4;
        check("shenzhen6", line6, "042", 400, 0, 0);
        line6[6] = '0';
        line6[7] = '2';
        check("wuxi", line6, "042", 400, 2, 0);
        line6[34] = 10;
        assertThrows(IllegalArgumentException.class, () -> Header.parse("wuxi", line6));
        assertThrows(IllegalArgumentException.class, () -> new Settings.Line("展厅", "/backup", "zhanting"));
    }

    private static byte[] head(int length) {
        byte[] data = new byte[length];
        System.arraycopy("HEAD".getBytes(StandardCharsets.US_ASCII), 0, data, 0, 4);
        data[6] = 7;
        data[7] = 2;
        return data;
    }

    private static byte[] aa(int length, int trainOffset) {
        byte[] data = new byte[length];
        data[0] = (byte) 0xaa;
        data[1] = (byte) 0xab;
        data[2] = (byte) 0xac;
        System.arraycopy("042   ".getBytes(StandardCharsets.US_ASCII), 0, data, trainOffset, 6);
        return data;
    }

    private static void date(byte[] data, int offset) {
        System.arraycopy(new byte[]{26, 11, 12, 8, 0, 0}, 0, data, offset, 6);
    }

    private static void check(String parser, byte[] data, String vehicle, int millis, int type, int order) {
        checkFields(parser, data, vehicle, millis, type, order);
        checkEquivalent(parser, Arrays.copyOf(data, data.length - 1));
        byte[] variant = data.clone();
        for (int offset = 0; offset < variant.length; offset++) {
            for (int value : new int[]{0, 1, 99, 128, 255}) {
                variant[offset] = (byte)value;
                checkEquivalent(parser, variant);
            }
            variant[offset] = data[offset];
        }
    }

    private static void checkFields(String parser, byte[] data, String vehicle, int millis, int type, int order) {
        Header old = Header.parse(parser, data);
        assertEquals(vehicle, old.vehicle, parser);
        assertEquals(SECONDS * 1000L + millis, old.time, parser);
        assertEquals(type, old.type, parser);
        assertEquals(order, old.order, parser);
        checkConfiguredFields(parser, data, vehicle, millis, type, order);
    }

    private static void checkConfiguredFields(String parser, byte[] data, String vehicle, int millis, int type, int order) {
        Header header = PRESETS.lines.get(parser).parse(data);
        assertEquals(vehicle, header.vehicle, parser);
        assertEquals(SECONDS * 1000L + millis, header.time, parser);
        assertEquals(type, header.type, parser);
        assertEquals(order, header.order, parser);
    }

    private static void checkEquivalent(String parser, byte[] data) {
        Settings.Line line = PRESETS.lines.get(parser);
        Header old;
        try {
            old = Header.parse(parser, data);
        } catch (RuntimeException rejected) {
            try {
                Header relaxed=line.parse(data);
                assertTrue(data.length<line.customHeader.minimumLength || relaxed.vehicle.length()<line.customHeader.minimumVehicleLength,
                        "Only the explicitly removed minimum-length restrictions may be relaxed: "+parser);
            } catch (RuntimeException alsoRejected) { }
            return;
        }
        Header configured = line.parse(data);
        assertEquals(old.vehicle, configured.vehicle, parser);
        assertEquals(old.time, configured.time, parser);
        assertEquals(old.type, configured.type, parser);
        assertEquals(old.order, configured.order, parser);
    }
}
