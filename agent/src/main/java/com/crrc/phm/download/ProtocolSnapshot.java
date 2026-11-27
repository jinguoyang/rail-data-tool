package com.crrc.phm.download;

import com.fasterxml.jackson.databind.JsonNode;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

final class ProtocolSnapshot {
    public String id;
    public String name;
    public String sha256;
    public JsonNode rule;
    public String version;
    public JsonNode content;

    static ProtocolSnapshot capture(String id, String name, CustomHeader header) {
        ProtocolSnapshot snapshot = new ProtocolSnapshot();
        snapshot.id = id;
        snapshot.name = name;
        snapshot.rule = header == null ? null : Extractor.JSON.valueToTree(header);
        MessageDigest digest = Extractor.digest();
        digest.update(id.getBytes(StandardCharsets.UTF_8));
        if (snapshot.rule == null) {
            hashClass(digest, Header.class);
            hashClass(digest, Header.Parser.class);
        } else {
            digest.update(snapshot.rule.toString().getBytes(StandardCharsets.UTF_8));
            hashClass(digest, CustomHeader.class);
            hashClass(digest, CustomHeader.Field.class);
        }
        snapshot.sha256 = Extractor.hex(digest.digest());
        return snapshot;
    }

    private static void hashClass(MessageDigest digest, Class<?> type) {
        try (InputStream input = type.getResourceAsStream("/" + type.getName().replace('.', '/') + ".class")) {
            if (input == null) throw new IOException("Missing parser class " + type.getName());
            byte[] buffer = new byte[8192];
            int size;
            while ((size = input.read(buffer)) != -1) digest.update(buffer, 0, size);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
