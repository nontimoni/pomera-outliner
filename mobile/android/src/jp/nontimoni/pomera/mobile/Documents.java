package jp.nontimoni.pomera.mobile;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** The bridge never receives a URI or a filesystem path. All provider I/O runs off the UI thread. */
final class Documents {
    private static final int MAX_BYTES = 8 * 1024 * 1024;

    static final class InvalidDocument extends IOException {
        private static final long serialVersionUID = 1L;
        final int message;
        InvalidDocument(int message) { this.message = message; }
    }

    static String mime(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        if (lower.endsWith(".txt")) return "text/plain";
        if (lower.endsWith(".json")) return "application/json";
        return null;
    }

    private static String sanitize(String name) {
        return name.replaceAll("[\\p{Cc}\\p{Cf}/\\\\:*?\"<>|]", "_")
                .replaceFirst("^[.\\s]+", "").trim();
    }

    static String exportName(String name) {
        String clean = sanitize(name == null ? "" : name);
        String type = mime(clean);
        String stem = type == null ? clean : clean.substring(0, clean.lastIndexOf('.')).trim();
        if (stem.isEmpty()) stem = "原稿";
        // Keep even a name composed of four-byte characters below 255 bytes.
        if (stem.codePointCount(0, stem.length()) > 60) {
            stem = stem.substring(0, stem.offsetByCodePoints(0, 60));
        }
        return stem + ("application/json".equals(type) ? ".json" : ".txt");
    }

    static String displayName(ContentResolver resolver, Uri uri, String fallback) {
        String[] columns = { OpenableColumns.DISPLAY_NAME };
        try (Cursor cursor = resolver.query(uri, columns, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                String name = cursor.getString(cursor.getColumnIndexOrThrow(columns[0]));
                if (name != null && !name.isEmpty()) return sanitize(name);
            }
        } catch (RuntimeException ignored) {
            // Some document providers grant write access without access to metadata.
        }
        return fallback;
    }

    static String read(ContentResolver resolver, Uri uri) throws IOException {
        try (InputStream stream = resolver.openInputStream(uri)) {
            if (stream == null) throw new IOException();
            return decode(stream);
        }
    }

    static String decode(InputStream stream) throws IOException {
        ByteArrayOutputStream data = new ByteArrayOutputStream();
        byte[] block = new byte[16384];
        for (int n; (n = stream.read(block)) != -1; ) {
            if (n > MAX_BYTES - data.size()) throw new InvalidDocument(R.string.too_large);
            data.write(block, 0, n);
        }
        // Report malformed text rather than importing irreversible replacement characters.
        String text = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(data.toByteArray())).toString();
        if (text.indexOf('\u0000') >= 0) throw new InvalidDocument(R.string.bad_encoding);
        return text.startsWith("\uFEFF") ? text.substring(1) : text;
    }

    static void stage(File cache, String text) throws IOException {
        if (text == null) throw new IOException();
        try (OutputStreamWriter writer = new OutputStreamWriter(
                new FileOutputStream(cache), StandardCharsets.UTF_8.newEncoder())) {
            writer.write(text);
        }
    }

    static void write(ContentResolver resolver, Uri uri, File cache) throws IOException {
        try (InputStream input = new FileInputStream(cache);
             OutputStream output = resolver.openOutputStream(uri, "wt")) {
            if (output == null) throw new IOException();
            byte[] block = new byte[16384];
            for (int n; (n = input.read(block)) != -1; ) output.write(block, 0, n);
        }
    }
}
