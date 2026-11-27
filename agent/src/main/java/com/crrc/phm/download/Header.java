package com.crrc.phm.download;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.Locale;

/** Header-only extraction; signal definitions never control raw record export. */
public final class Header {
    public final String vehicle;
    public final long time;
    public final int type;
    public final int order;

    Header(String vehicle, long time, int type, int order) {
        this.vehicle = vehicle;
        this.time = time;
        this.type = type;
        this.order = order;
    }

    public static Header parse(String parser, byte[] bytes) {
        return Parser.resolve(parser).parse(bytes);
    }

    enum Parser {
        SUZHOU3, SUZHOU4, SUZHOU5, SUZHOU6, SUZHOU8, SUZHOUS1,
        SHENZHEN3, SHENZHEN6, SHENZHEN12,
        GUIYANG2, GUIYANG2DOOR, GUIYANG3,
        HANGZHOU, HANGZHOU3, HANGZHOU4, HANGZHOU5, HANGZHOU6, HANGQUICK,
        SHAOXING2, WUXI;

        static Parser resolve(String id) {
            try {
                return valueOf(id.toUpperCase(Locale.ROOT));
            } catch (IllegalArgumentException e) {
                throw new IllegalArgumentException("Unsupported parser: " + id, e);
            }
        }

        Header parse(byte[] data) {
            ByteBuffer b = ByteBuffer.wrap(data);
            switch (this) {
                case SUZHOU5:
                case SUZHOU6:
                    return suzhou56(this == SUZHOU5, data, b);
                case SHENZHEN12:
                    requireAa(data, 33);
                    int type = (u8(data, 3) << 16) | (u8(data, 4) << 8) | u8(data, 5);
                    return new Header(vehicle(data, 12), calendar(data, 18, splitMillis(data, 24)), type, 1);
                case SUZHOU3:
                    requireHead(data, 19);
                    return new Header(numberVehicle(data[9]), epoch(b, 11, 0), u8(data, 6), u16(b, 17));
                case SUZHOU4:
                    requireHead(data, 19);
                    return new Header(numberVehicle(b.getShort(9)), epoch(b, 11, 0), u8(data, 6), u16(b, 17));
                case SUZHOU8:
                    requireHead(data, 17);
                    return new Header(numberVehicle(data[9]), epoch(b, 11, 0), u8(data, 6), 1);
                case SUZHOUS1:
                case GUIYANG2:
                case HANGZHOU:
                case HANGZHOU5:
                    requireHead(data, this == HANGZHOU ? 19 : 18);
                    return new Header(numberVehicle(b.getShort(10)), epoch(b, 12, this == HANGZHOU5 ? 0 : -28800),
                            u8(data, 6), u8(data, 7));
                case GUIYANG2DOOR:
                    requireHead(data, 988);
                    return new Header(numberVehicle(data[987]), calendar(data, 980, u8(data, 986)), u8(data, 6), u8(data, 7));
                case GUIYANG3:
                case SHAOXING2:
                    requireHead(data, 20);
                    int millis = this == GUIYANG3 ? b.getShort(18) : decimalMillis(data, 18);
                    return new Header(numberVehicle(b.getShort(10)), calendar(data, 12, millis), u8(data, 6), u8(data, 7));
                case HANGZHOU3:
                    requireAa(data, 26);
                    return new Header(vehicle(data, 12), calendar(data, 18, decimalMillis(data, 24)), u8(data, 5), 0);
                case HANGZHOU4:
                    // This layout has no marker check in the reference parser.
                    requireLength(data, 27);
                    return new Header(numberVehicle(b.getInt(14)), calendar(data, 20, 0), 0, u16(b, 6));
                case HANGZHOU6:
                case HANGQUICK:
                    requireAa(data, 23);
                    String train = vehicle(data, 9);
                    if (this == HANGQUICK && train.length() < 3) throw new IllegalArgumentException("车辆编号无效");
                    return new Header(train, calendar(data, 15, splitMillis(data, 21)), 0, 0);
                case SHENZHEN3:
                    requireAa(data, 34);
                    return new Header(vehicle(data, 18), calendar(data, 24, splitMillis(data, 30)), u8(data, 5), u8(data, 10));
                case SHENZHEN6:
                case WUXI:
                    requireAa(data, 35);
                    int projectType = this == WUXI ? wuxiType(data) : 0;
                    return new Header(vehicle(data, 12), calendar(data, 28, u8(data, 34) * 100), projectType, 0);
                default:
                    throw new AssertionError(this);
            }
        }
    }

    private static Header suzhou56(boolean line5, byte[] bytes, ByteBuffer b) {
        requireHead(bytes, line5 ? 20 : 26);
        if (bytes[4] != 4 || bytes[5] != (line5 ? 5 : 6)) throw new IllegalArgumentException("苏州线路标识不符");
        // Milliseconds are at 16..17. Bytes 18..19 are reserved.
        return new Header(numberVehicle(b.getShort(10)), epoch(b, 12, line5 ? -28800 : 0),
                u8(bytes, 6), u8(bytes, 7));
    }

    private static void requireLength(byte[] data, int minimum) {
        if (data.length < minimum) throw new IllegalArgumentException("报文长度不足 " + minimum + " 字节");
    }

    private static void requireHead(byte[] data, int minimum) {
        requireLength(data, minimum);
        if (data[0] != 'H' || data[1] != 'E' || data[2] != 'A' || data[3] != 'D') throw new IllegalArgumentException("HEAD 包头标识不符");
    }

    private static void requireAa(byte[] data, int minimum) {
        requireLength(data, minimum);
        if (u8(data, 0) != 0xaa || u8(data, 1) != 0xab || u8(data, 2) != 0xac) throw new IllegalArgumentException("AA AB AC 包头标识不符");
    }

    private static int u8(byte[] data, int offset) { return Byte.toUnsignedInt(data[offset]); }
    private static int u16(ByteBuffer data, int offset) { return Short.toUnsignedInt(data.getShort(offset)); }

    private static String numberVehicle(int vehicle) {
        if (vehicle < 0) throw new IllegalArgumentException("车辆编号无效");
        return Integer.toString(vehicle);
    }

    private static String vehicle(byte[] data, int offset) {
        String train = new String(data, offset, 6, StandardCharsets.US_ASCII).trim();
        if (!train.matches("[A-Za-z0-9_-]{1,32}")) throw new IllegalArgumentException("车辆编号无效");
        return train;
    }

    private static int wuxiType(byte[] data) {
        switch (new String(data, 6, 6, StandardCharsets.US_ASCII).trim()) {
            case "01": return 1;
            case "02": return 2;
            default: throw new IllegalArgumentException("无锡报文的项目编号无效");
        }
    }

    private static long epoch(ByteBuffer data, int offset, int adjustmentSeconds) {
        int millis = checkedMillis(data.getShort(offset + 4));
        return (data.getInt(offset) + (long) adjustmentSeconds) * 1000 + millis;
    }

    private static int splitMillis(byte[] data, int offset) {
        return u8(data, offset) * 100 + u8(data, offset + 1);
    }

    // Two decimal components are concatenated in the Shaoxing 2 and Hangzhou 3 parsers.
    private static int decimalMillis(byte[] data, int offset) {
        return Integer.parseInt(Byte.toString(data[offset]) + Byte.toString(data[offset + 1]));
    }

    private static int checkedMillis(int millis) {
        if (millis < 0 || millis > 999) throw new IllegalArgumentException("毫秒无效");
        return millis;
    }

    private static long calendar(byte[] data, int offset, int millis) {
        return LocalDateTime.of(2000 + u8(data, offset), u8(data, offset + 1), u8(data, offset + 2),
                u8(data, offset + 3), u8(data, offset + 4), u8(data, offset + 5), checkedMillis(millis) * 1000000)
                .toInstant(ZoneOffset.ofHours(8)).toEpochMilli();
    }
}
