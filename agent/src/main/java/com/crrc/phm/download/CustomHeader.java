package com.crrc.phm.download;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.util.Map;

/** Bounded field reads for custom layouts; all offsets are relative to the start of a record. */
public final class CustomHeader {
    public String marker = "";
    public int minimumLength = 1;
    public int minimumVehicleLength = 1;
    public Field vehicle;
    public String timeKind = "epochSeconds";
    public Field time;
    public Field millis;
    public int adjustmentSeconds;
    public Field type;
    public Field order;

    public static final class Field {
        public String encoding;
        public int offset;
        public int length;
        public int value;
        public Map<String, Integer> mapping;

        int width() {
            if (encoding == null) throw new IllegalArgumentException("请选择字段编码");
            switch (encoding) {
                case "constant": return 0;
                case "asciiMap":
                    if (mapping == null || mapping.isEmpty() || mapping.size() > 100) throw new IllegalArgumentException("请设置 ASCII 映射");
                    for (Map.Entry<String,Integer> item : mapping.entrySet()) {
                        if (!item.getKey().matches("[A-Za-z0-9_-]{1,32}") || item.getKey().length() > length
                                || item.getValue() == null || item.getValue() < 0 || item.getValue() > 0xffffff) {
                            throw new IllegalArgumentException("ASCII 映射键或数值无效");
                        }
                    }
                    // Uses the same byte width as an ASCII field.
                case "ascii":
                    if (length < 1 || length > 32) throw new IllegalArgumentException("ASCII 字段长度须为 1～32");
                    return length;
                case "u8": case "i8": case "u8x100": return 1;
                case "u16be": case "u16le": case "i16be": case "i16le": case "split100": case "decimalPair": return 2;
                case "u24be": case "u24le": case "i24be": case "i24le": return 3;
                case "u32be": case "u32le": case "i32be": case "i32le": return 4;
                case "i64be": case "i64le": case "u64be": case "u64le": return 8;
                default: throw new IllegalArgumentException("字段编码无效：" + encoding);
            }
        }

        long number(byte[] bytes) {
            if (encoding.equals("constant")) return value;
            ByteBuffer buffer = ByteBuffer.wrap(bytes);
            if (encoding.endsWith("le")) buffer.order(ByteOrder.LITTLE_ENDIAN);
            switch (encoding) {
                case "u8": return Byte.toUnsignedInt(bytes[offset]);
                case "i8": return bytes[offset];
                case "i16be": case "i16le": return buffer.getShort(offset);
                case "i32be": case "i32le": return buffer.getInt(offset);
                case "u8x100": return Byte.toUnsignedInt(bytes[offset]) * 100;
                case "u16be": case "u16le": return Short.toUnsignedInt(buffer.getShort(offset));
                case "split100": return Byte.toUnsignedInt(bytes[offset]) * 100 + Byte.toUnsignedInt(bytes[offset + 1]);
                case "decimalPair": return Integer.parseInt(Byte.toString(bytes[offset]) + Byte.toString(bytes[offset + 1]));
                case "asciiMap":
                    Integer mapped = mapping.get(new String(bytes, offset, length, StandardCharsets.US_ASCII).trim());
                    if (mapped == null) throw new IllegalArgumentException("报文值不在 ASCII 映射中");
                    return mapped;
                case "u24be": case "u24le": case "i24be": case "i24le":
                    int n=encoding.endsWith("le") ? Byte.toUnsignedInt(bytes[offset]) | (Byte.toUnsignedInt(bytes[offset+1])<<8) | (Byte.toUnsignedInt(bytes[offset+2])<<16)
                            : (Byte.toUnsignedInt(bytes[offset])<<16) | (Byte.toUnsignedInt(bytes[offset+1])<<8) | Byte.toUnsignedInt(bytes[offset+2]);
                    return encoding.startsWith("i") && (n & 0x800000)!=0 ? n-0x1000000 : n;
                case "u32be": case "u32le": return Integer.toUnsignedLong(buffer.getInt(offset));
                case "i64be": case "i64le": return buffer.getLong(offset);
                case "u64be": case "u64le":
                    long value=buffer.getLong(offset);
                    if (value<0) throw new IllegalArgumentException("无符号 64 位值超出可处理范围");
                    return value;
                default: throw new IllegalArgumentException("字段必须为数值");
            }
        }
    }

    private byte[] markerBytes;
    private int requiredLength;

    void validate() {
        String hex = marker == null ? "" : marker.replaceAll("\\s+", "");
        if (hex.length() > 64 || !hex.matches("(?:[0-9A-Fa-f]{2})*")) throw new IllegalArgumentException("包头标识须为最多 32 字节的十六进制");
        markerBytes = new byte[hex.length() / 2];
        for (int i = 0; i < markerBytes.length; i++) markerBytes[i] = (byte) Integer.parseInt(hex.substring(i * 2, i * 2 + 2), 16);
        if (Math.abs((long)adjustmentSeconds) > 86400) {
            throw new IllegalArgumentException("最小报文长度或时间修正超出范围");
        }
        requiredLength = Math.max(1, markerBytes.length);
        require(vehicle, true, false, 0);
        if (timeKind == null || time == null) throw new IllegalArgumentException("时间字段不能为空");
        switch (timeKind) {
            case "calendar": require(time, false, false, 6); break;
            case "epochSeconds": case "epochMillis": require(time, false, false, 0); break;
            default: throw new IllegalArgumentException("时间格式无效");
        }
        if (millis != null && !timeKind.equals("epochMillis")) require(millis, false, true, 0);
        require(type, false, true, 0);
        require(order, false, true, 0);
        if (millis != null && "constant".equals(millis.encoding)) bounded(millis.value, 999);
        if ("constant".equals(type.encoding)) bounded(type.value, 0xffffff);
        if ("constant".equals(order.encoding)) bounded(order.value, 65535);
    }

    private void require(Field field, boolean ascii, boolean constant, int fixedWidth) {
        if (field == null) throw new IllegalArgumentException("自定义包头字段不能为空");
        int width = fixedWidth == 0 ? field.width() : fixedWidth;
        if (field.offset < 0 || field.offset > 65536 - width
                || (fixedWidth == 0 && ((!ascii && "ascii".equals(field.encoding))
                || (!constant && "constant".equals(field.encoding))))) {
            throw new IllegalArgumentException("字段偏移或编码无效");
        }
        if (width>0) requiredLength = Math.max(requiredLength, field.offset + width);
    }

    Header parse(byte[] bytes) {
        if (bytes.length < requiredLength) throw new IllegalArgumentException("报文长度不足 " + requiredLength + " 字节");
        for (int i = 0; i < markerBytes.length; i++) {
            if (bytes[i] != markerBytes[i]) throw new IllegalArgumentException("包头标识不符");
        }
        String train;
        if ("ascii".equals(vehicle.encoding)) {
            train = new String(bytes, vehicle.offset, vehicle.length, StandardCharsets.US_ASCII).trim();
        } else {
            long number = vehicle.number(bytes);
            if (number < 0 && vehicle.encoding.startsWith("i")) {
                throw new IllegalArgumentException("车辆编号无效");
            }
            train = Long.toString(number);
        }
        if (!train.matches("[A-Za-z0-9_-]{1,32}")) throw new IllegalArgumentException("车辆编号无效");
        long ms = millis == null || timeKind.equals("epochMillis") ? 0 : bounded(millis.number(bytes), 999);
        long timestamp;
        if (timeKind.equals("calendar")) {
            int p = time.offset;
            timestamp = LocalDateTime.of(2000 + Byte.toUnsignedInt(bytes[p]), Byte.toUnsignedInt(bytes[p + 1]),
                    Byte.toUnsignedInt(bytes[p + 2]), Byte.toUnsignedInt(bytes[p + 3]), Byte.toUnsignedInt(bytes[p + 4]),
                    Byte.toUnsignedInt(bytes[p + 5])).toInstant(ZoneOffset.ofHours(8)).toEpochMilli();
        } else {
            timestamp = time.number(bytes);
            if (timeKind.equals("epochSeconds")) timestamp = Math.multiplyExact(timestamp, 1000);
        }
        timestamp = Math.addExact(timestamp, adjustmentSeconds * 1000L + ms);
        return new Header(train, timestamp, bounded(type.number(bytes), 0xffffff), bounded(order.number(bytes), 65535));
    }

    private static int bounded(long value, int maximum) {
        if (value < 0 || value > maximum) throw new IllegalArgumentException("包头字段数值超出范围");
        return (int)value;
    }
}
