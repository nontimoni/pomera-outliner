package jp.nontimoni.pomera.mobile;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.CharBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.zip.ZipEntry;
import java.util.zip.ZipException;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

/** The two-file Pomera outline exchange format. No member ever becomes a filesystem path. */
final class RevisionZip {
    static final int LIMIT = 8 * 1024 * 1024;
    private static final int MANIFEST_LIMIT = 2 * 1024 * 1024;
    private static final int ARCHIVE_LIMIT = LIMIT + MANIFEST_LIMIT + 65536;
    private static final String MANIFEST = "manifest.json";
    private static final String PAYLOAD = "payload/document.json";

    static final class Invalid extends IOException {
        private static final long serialVersionUID = 1L;
        Invalid(String message) { super(message); }
        Invalid() { this("同期データが壊れているか、転送が完了していません。"); }
    }

    static String[] read(InputStream stream, String doc, String rev) throws IOException {
        Transfer wire = new Transfer(stream);
        try (ZipInputStream zip = new ZipInputStream(new BufferedInputStream(wire))) {
            ZipEntry first = zip.getNextEntry();
            if (first == null || !MANIFEST.equals(first.getName())) throw new Invalid();
            ByteBuffer header = unpack(zip, MANIFEST_LIMIT);
            verifyId(doc, rev, header);
            String manifest = StandardCharsets.UTF_8.newDecoder().decode(header).toString();
            // Desktop writes the canonical manifest first, even for large ThinkDraw projects.
            // Skip those without inflating or retaining any of their assets.
            if (field(manifest, "\"kind\":\"thinkdraw\",")
                    && field(manifest, "\"document_id\":\"" + doc + "\",")) return null;
            return new String[] {manifest, payload(zip, wire, first, doc, manifest).toString()};
        } catch (ZipException | EOFException | IllegalArgumentException e) {
            throw new Invalid();
        } catch (CharacterCodingException e) {
            throw new Invalid("同期データの文字コードが正しい UTF-8 ではありません。");
        }
    }

    // Release the raw UTF-8 buffer before allocating the potentially large UTF-16 String.
    private static CharBuffer payload(ZipInputStream zip, Transfer wire, ZipEntry first,
                                      String doc, String manifest) throws IOException {
        ZipEntry second = zip.getNextEntry();
        if (second == null || !PAYLOAD.equals(second.getName())) throw new Invalid();
        ByteBuffer body = unpack(zip, LIMIT);
        wire.checkDirectory(first, second);
        verifyFile(doc, manifest, body);
        return StandardCharsets.UTF_8.newDecoder().decode(body);
    }

    static void write(OutputStream stream, String doc, String rev, String manifest, String payload)
            throws IOException {
        try (OutputStream output = stream) {
            ByteBuffer header = encode(manifest, MANIFEST_LIMIT);
            ByteBuffer body = encode(payload, LIMIT);
            verifyId(doc, rev, header);
            verifyFile(doc, manifest, body);
            try (ZipOutputStream zip = new ZipOutputStream(output)) {
                put(zip, MANIFEST, header);
                put(zip, PAYLOAD, body);
            }
        } catch (CharacterCodingException e) {
            throw new Invalid("同期データに UTF-8 で保存できない文字があります。");
        }
    }

    private static void put(ZipOutputStream zip, String name, ByteBuffer bytes) throws IOException {
        zip.putNextEntry(new ZipEntry(name));
        zip.write(bytes.array(), bytes.arrayOffset() + bytes.position(), bytes.remaining());
        zip.closeEntry();
    }

    private static Invalid tooLarge(int limit) {
        return new Invalid(limit == LIMIT ? "同期できる原稿は 8 MiB までです。"
                : "同期データの容量が上限を超えています。");
    }

    private static ByteBuffer encode(String text, int limit) throws IOException {
        if (text == null) throw new Invalid();
        if (text.length() > limit) throw tooLarge(limit);
        ByteBuffer bytes = StandardCharsets.UTF_8.newEncoder().encode(CharBuffer.wrap(text));
        if (bytes.remaining() > limit) throw tooLarge(limit);
        return bytes;
    }

    private static ByteBuffer unpack(ZipInputStream zip, int limit) throws IOException {
        ByteArrayOutputStream data = new ByteArrayOutputStream();
        byte[] block = new byte[16384];
        for (int n; (n = zip.read(block)) != -1; ) {
            if (n > limit - data.size()) throw tooLarge(limit);
            data.write(block, 0, n);
        }
        return ByteBuffer.wrap(data.toByteArray());
    }

    private static String hash(ByteBuffer bytes) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            digest.update(bytes.duplicate());
            StringBuilder result = new StringBuilder(64);
            String hex = "0123456789abcdef";
            for (byte b : digest.digest()) {
                result.append(hex.charAt((b & 255) >>> 4)).append(hex.charAt(b & 15));
            }
            return result.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new AssertionError(e);
        }
    }

    private static void verifyId(String doc, String rev, ByteBuffer header) throws Invalid {
        if (doc == null || !doc.matches("[0-9a-f]{32}") || !hash(header).equals(rev)) {
            throw new Invalid("同期データの原稿 ID または版 ID が一致しません。");
        }
    }

    // Match only at a top-level key in the desktop's compact, sorted JSON. The editor
    // separately parses the complete manifest, checks its canonical form and semantic digest.
    private static boolean field(String json, String expected) {
        int depth = 0;
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (c == '"') {
                if (depth == 1 && json.startsWith(expected, i)) return true;
                while (++i < json.length() && json.charAt(i) != '"') {
                    if (json.charAt(i) == '\\') i++;
                }
            } else if (c == '{' || c == '[') depth++;
            else if (c == '}' || c == ']') depth--;
        }
        return false;
    }

    private static void verifyFile(String doc, String manifest, ByteBuffer body) throws Invalid {
        String files = "\"document_id\":\"" + doc + "\",\"files\":{\"document.json\":{\"sha256\":\""
                + hash(body) + "\",\"size\":" + body.remaining() + "}},\"kind\":\"outline\",";
        if (!field(manifest, files)) throw new Invalid("同期データの原稿 ID または本文が一致しません。");
    }

    // ZipInputStream validates entry data and CRCs but accepts streams cut off before
    // the central directory. Retain just the trailer to check both directory records,
    // their local offsets and the end marker, including on non-seekable SAF providers.
    private static final class Transfer extends FilterInputStream {
        private final byte[] tail = new byte[4096];
        private int total;

        Transfer(InputStream input) { super(input); }

        @Override public int read() throws IOException {
            byte[] one = new byte[1];
            return read(one, 0, 1) < 0 ? -1 : one[0] & 255;
        }

        @Override public int read(byte[] bytes, int offset, int length) throws IOException {
            int remaining = ARCHIVE_LIMIT - total;
            int n = in.read(bytes, offset, Math.min(Math.min(length, tail.length), remaining + 1));
            if (n == 0 && length != 0) throw new Invalid();
            if (n <= 0) return n;
            if (n > remaining) throw tooLarge(ARCHIVE_LIMIT);
            int pos = total % tail.length;
            int first = Math.min(n, tail.length - pos);
            System.arraycopy(bytes, offset, tail, pos, first);
            System.arraycopy(bytes, offset + first, tail, 0, n - first);
            total += n;
            return n;
        }

        void checkDirectory(ZipEntry first, ZipEntry second) throws IOException {
            byte[] scratch = new byte[tail.length];
            while (read(scratch) != -1) { /* include bytes beyond the inflater's read-ahead */ }
            int pos = total % tail.length;
            System.arraycopy(tail, pos, scratch, 0, tail.length - pos);
            System.arraycopy(tail, 0, scratch, tail.length - pos, pos);
            ByteBuffer b = ByteBuffer.wrap(scratch).order(ByteOrder.LITTLE_ENDIAN);
            int end = scratch.length - 22;
            int directory = b.getInt(end + 16);
            int size = b.getInt(end + 12);
            if (b.getInt(end) != 0x06054b50 || b.getInt(end + 4) != 0
                    || b.getShort(end + 8) != 2 || b.getShort(end + 10) != 2
                    || b.getShort(end + 20) != 0 || size < 0 || size > end
                    || directory != total - 22 - size) throw new Invalid();
            int p = end - size;
            long offset = 0;
            for (ZipEntry entry : new ZipEntry[] {first, second}) {
                byte[] name = entry.getName().getBytes(StandardCharsets.US_ASCII);
                if (p + 46 + name.length > end) throw new Invalid();
                int flags = b.getShort(p + 8) & 65535;
                int type = b.getShort(p + 40) & 0xf000;
                if (b.getInt(p) != 0x02014b50 || (flags & ~0x080e) != 0
                        || b.getShort(p + 10) != entry.getMethod()
                        || b.getInt(p + 16) != (int) entry.getCrc()
                        || b.getInt(p + 20) != entry.getCompressedSize()
                        || b.getInt(p + 24) != entry.getSize()
                        || b.getShort(p + 28) != name.length || b.getShort(p + 34) != 0
                        || (type != 0 && type != 0x8000)
                        || b.getInt(p + 42) != offset) throw new Invalid();
                for (int i = 0; i < name.length; i++) {
                    if (b.get(p + 46 + i) != name[i]) throw new Invalid();
                }
                p += 46 + name.length + (b.getShort(p + 30) & 65535) + (b.getShort(p + 32) & 65535);
                int extra = entry.getExtra() == null ? 0 : entry.getExtra().length;
                int descriptor = (flags & 8) == 0 ? 0 : 16;
                offset += 30 + name.length + extra + entry.getCompressedSize() + descriptor;
            }
            if (p != end || offset != directory) throw new Invalid();
        }
    }
}
