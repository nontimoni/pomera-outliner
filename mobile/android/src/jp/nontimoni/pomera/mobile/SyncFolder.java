package jp.nontimoni.pomera.mobile;

import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.UriPermission;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.FileOutputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.LinkedHashSet;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

/** Local SAF exchange for immutable Pomera packages. All access runs on SYNC_IO. */
final class SyncFolder {
    private static final String AUTHORITY = "com.android.externalstorage.documents";
    private static final int ACCESS = Intent.FLAG_GRANT_READ_URI_PERMISSION
            | Intent.FLAG_GRANT_WRITE_URI_PERMISSION;
    private static final Pattern DOC = Pattern.compile("[a-f0-9]{32}");
    private static final Pattern REV = Pattern.compile("[a-f0-9]{64}");
    private static final String EXT = ".pmsync";
    private static final String INVALID = "invalid";
    private static final String NO_ACCESS = "同期フォルダーを開けません。端末内のフォルダーを選び直してください。";
    private static final String TOO_MANY = "同期するファイル数が多すぎます。";
    private static final String[] COLUMNS = {
            Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE
    };
    private static final class Problem extends IOException {
        private static final long serialVersionUID = 1L;
        Problem(String message) { super(message); }
    }

    private final ContentResolver resolver;
    private final SharedPreferences preferences;

    SyncFolder(Context context) {
        resolver = context.getContentResolver();
        preferences = context.getSharedPreferences("sync-folder", Context.MODE_PRIVATE);
    }

    static Intent picker() {
        return new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                .putExtra(Intent.EXTRA_LOCAL_ONLY, true)
                .addFlags(ACCESS | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
    }

    static String error(String message) {
        return "{\"ok\":false,\"error\":" + JSONObject.quote(message) + "}";
    }

    private static JSONObject ok() throws JSONException {
        return new JSONObject().put("ok", true);
    }

    private static String status(String folder, String name) throws JSONException {
        return ok().put("folder", folder).put("name", name).toString();
    }

    // Only Android's local provider has the volume:relative/path IDs and local
    // rename semantics used below. Never treat an incoming JS string as a URI.
    private static void validateTree(Uri tree) throws Problem {
        if (!AUTHORITY.equals(tree.getAuthority()) || !DocumentsContract.isTreeUri(tree)) {
            throw new Problem("内部ストレージまたはSDカード内の同期フォルダーを選んでください。");
        }
        String id = DocumentsContract.getTreeDocumentId(tree);
        int colon = id.indexOf(':');
        if (!DocumentsContract.buildTreeDocumentUri(AUTHORITY, id).equals(tree)
                || colon <= 0 || colon != id.lastIndexOf(':') || id.indexOf('\\') >= 0
                || id.indexOf('\0') >= 0 || id.substring(0, colon).contains("/")) {
            throw new Problem(NO_ACCESS);
        }
        for (String part : id.substring(colon + 1).split("/", -1)) {
            if (part.isEmpty() || part.equals(".") || part.equals("..")) {
                throw new Problem("ストレージの直下を避け、同期専用のフォルダーを選んでください。");
            }
        }
    }

    private static Uri root(Uri tree) {
        return DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
    }

    private static Uri child(Uri directory, String name) {
        return DocumentsContract.buildDocumentUriUsingTree(directory,
                DocumentsContract.getDocumentId(directory) + "/" + name);
    }

    private void requireGrant(Uri tree) {
        for (UriPermission p : resolver.getPersistedUriPermissions()) {
            if (tree.equals(p.getUri()) && p.isReadPermission() && p.isWritePermission()) return;
        }
        throw new SecurityException();
    }

    private void release(String folder) {
        if (folder.isEmpty()) return;
        try {
            resolver.releasePersistableUriPermission(Uri.parse(folder), ACCESS);
        } catch (SecurityException ignored) {
            // Android may already have revoked the grant.
        }
    }

    private String directoryName(Uri tree) throws Problem {
        String[] columns = {Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE, Document.COLUMN_FLAGS};
        try (Cursor c = resolver.query(root(tree), columns, null, null, null)) {
            if (c == null || !c.moveToFirst() || !Document.MIME_TYPE_DIR.equals(c.getString(1))
                    || (c.getInt(2) & Document.FLAG_DIR_SUPPORTS_CREATE) == 0) {
                throw new Problem(NO_ACCESS);
            }
            String name = c.getString(0);
            return name == null ? "同期フォルダー" : name.replaceAll("[\\p{Cc}\\p{Cf}]", "_");
        }
    }

    String choose(Uri tree, int flags) {
        String previous = preferences.getString("tree", "");
        String next = tree.toString();
        boolean rollbackGrant = false;
        try {
            validateTree(tree);
            if ((flags & ACCESS) != ACCESS) throw new SecurityException();
            resolver.takePersistableUriPermission(tree, ACCESS);
            rollbackGrant = !previous.equals(next);
            requireGrant(tree);
            String response = status(next, directoryName(tree));
            if (!preferences.edit().putString("tree", next).commit()) {
                preferences.edit().putString("tree", previous).commit();
                throw new Problem("同期フォルダーの設定を保存できませんでした。");
            }
            rollbackGrant = false;
            if (!previous.equals(next)) release(previous);
            return response;
        } catch (Problem e) {
            return error(e.getMessage());
        } catch (JSONException | RuntimeException e) {
            return error(NO_ACCESS);
        } finally {
            if (rollbackGrant) release(next);
        }
    }

    String execute(JSONObject request, long deadline) {
        String op = request.optString("op");
        try {
            checkTime(deadline);
            String folder = preferences.getString("tree", "");
            if ("disconnect".equals(op)) {
                if (!preferences.edit().remove("tree").commit()) {
                    throw new Problem("同期フォルダーの設定を解除できませんでした。");
                }
                release(folder);
                return status("", "");
            }
            if ("status".equals(op) && folder.isEmpty()) return status("", "");
            if (folder.isEmpty() || (!"status".equals(op) && !folder.equals(request.opt("folder")))) {
                throw new Problem("同期フォルダーの設定が変わりました。もう一度同期してください。");
            }
            Uri tree = Uri.parse(folder);
            validateTree(tree);
            requireGrant(tree);
            if ("status".equals(op)) return status(folder, directoryName(tree));
            Uri base = root(tree);
            if ("list".equals(op)) return ok().put("files", list(base, deadline)).toString();
            String doc = request.getString("doc"), rev = request.getString("rev");
            if (!DOC.matcher(doc).matches() || !REV.matcher(rev).matches()) {
                throw new Problem("同期データのIDが不正です。");
            }
            if ("read".equals(op)) {
                String[] data = read(child(child(base, doc), rev + EXT), doc, rev);
                if (data == null) return ok().put("skip", true).toString();
                return ok().put("manifest", data[0]).put("payload", data[1]).toString();
            }
            if ("write".equals(op)) {
                publish(base, doc, rev, request.getString("manifest"), request.getString("payload"), deadline);
                return ok().toString();
            }
            return error("同期処理を確認できません。");
        } catch (Problem | RevisionZip.Invalid e) {
            return error(e.getMessage());
        } catch (SecurityException e) {
            return error(NO_ACCESS);
        } catch (IOException | JSONException | RuntimeException e) {
            if ("status".equals(op)) return error(NO_ACCESS);
            return error("write".equals(op)
                    ? "同期データを保存できません。空き容量とフォルダーの権限を確認してください。"
                    : "同期データを読み込めません。転送の完了を待ってください。");
        }
    }

    private static void checkTime(long deadline) throws Problem {
        if (SystemClock.elapsedRealtime() >= deadline) {
            throw new Problem("同期に時間がかかっています。しばらくしてからもう一度お試しください。");
        }
    }

    private static final class Scan {
        int entries;
        final Set<String> bad = new LinkedHashSet<>();
    }

    // Return only immediate, canonical IDs. An ambiguous package blocks its own
    // history; valid documents elsewhere in the exchange can still synchronize.
    private Set<String> children(Uri directory, String doc, Scan scan) throws IOException {
        String parent = DocumentsContract.getDocumentId(directory);
        Uri query = DocumentsContract.buildChildDocumentsUriUsingTree(directory, parent);
        Set<String> found = new LinkedHashSet<>();
        try (Cursor c = resolver.query(query, COLUMNS, null, null, null)) {
            if (c == null || c.getExtras().getBoolean(DocumentsContract.EXTRA_LOADING)
                    || c.getExtras().containsKey(DocumentsContract.EXTRA_ERROR)) throw new IOException();
            while (c.moveToNext()) {
                if (++scan.entries > 20000) throw new Problem(TOO_MANY);
                String name = c.getString(1);
                if (name == null) throw new IOException();
                boolean isDir = Document.MIME_TYPE_DIR.equals(c.getString(2));
                boolean exact = (parent + "/" + name).equals(c.getString(0));
                if (doc == null) {
                    if (!DOC.matcher(name).matches()) continue;
                    if (!found.add(name) || !isDir || !exact) scan.bad.add(name);
                } else if (name.endsWith(EXT)) {
                    String rev = name.substring(0, name.length() - EXT.length());
                    if (isDir || !exact || !REV.matcher(rev).matches() || !found.add(rev)) scan.bad.add(doc);
                }
            }
        }
        return found;
    }

    private JSONObject list(Uri base, long deadline) throws IOException, JSONException {
        JSONObject files = new JSONObject();
        Scan scan = new Scan();
        int total = 0;
        for (String doc : children(base, null, scan)) {
            checkTime(deadline);
            if (!scan.bad.contains(doc)) {
                Set<String> revisions = children(child(base, doc), doc, scan);
                total += revisions.size();
                if (total > 10000) throw new Problem(TOO_MANY);
                if (!scan.bad.contains(doc)) {
                    files.put(doc, new JSONArray(revisions));
                    continue;
                }
            }
            files.put(doc, new JSONArray().put(INVALID));
        }
        return files;
    }

    private String[] read(Uri file, String doc, String rev) throws IOException {
        try (InputStream in = resolver.openInputStream(file)) {
            if (in == null) throw new IOException();
            return RevisionZip.read(in, doc, rev);
        }
    }

    private void confirm(Uri file, String doc, String rev, String manifest, String payload) throws IOException {
        String[] actual = read(file, doc, rev);
        if (actual == null || !manifest.equals(actual[0]) || !payload.equals(actual[1])) {
            throw new Problem("同じIDの同期データと内容が一致しません。既存のファイルは保持しました。");
        }
    }

    private void stage(Uri file, String doc, String rev, String manifest, String payload) throws IOException {
        ParcelFileDescriptor descriptor = resolver.openFileDescriptor(file, "wt");
        if (descriptor == null) throw new IOException();
        try (FileOutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(descriptor)) {
            // Let the ZIP writer finish and close its stream before syncing the descriptor.
            RevisionZip.write(new FilterOutputStream(out) {
                @Override public void write(byte[] b, int off, int len) throws IOException {
                    out.write(b, off, len);
                }
                @Override public void close() throws IOException { flush(); }
            }, doc, rev, manifest, payload);
            out.getFD().sync();
        }
    }

    private boolean exists(Uri dir, String doc, String rev) throws IOException {
        Scan scan = new Scan();
        boolean exists = children(dir, doc, scan).contains(rev);
        if (scan.bad.contains(doc)) throw new Problem("原稿の同期フォルダーに不正なファイルがあります。");
        return exists;
    }

    private void publish(Uri base, String doc, String rev, String manifest, String payload, long deadline)
            throws IOException {
        Uri dir = child(base, doc);
        Scan scan = new Scan();
        if (!children(base, null, scan).contains(doc)) {
            checkTime(deadline);
            if (!dir.equals(DocumentsContract.createDocument(resolver, base, Document.MIME_TYPE_DIR, doc))) {
                throw new IOException();
            }
        } else if (scan.bad.contains(doc)) {
            throw new Problem("原稿の同期フォルダーが不正です。");
        }
        String name = rev + EXT;
        Uri target = child(dir, name);
        if (!exists(dir, doc, rev)) {
            checkTime(deadline);
            String tmp = ".revision-" + UUID.randomUUID() + ".tmp";
            Uri temporary = DocumentsContract.createDocument(resolver, dir, "application/octet-stream", tmp);
            // Never open or clean up a URI outside our exact staging path.
            if (!child(dir, tmp).equals(temporary)) throw new IOException();
            try {
                stage(temporary, doc, rev, manifest, payload);
                confirm(temporary, doc, rev, manifest, payload);
                // A transport may have supplied the same immutable revision during staging.
                if (!exists(dir, doc, rev)) {
                    checkTime(deadline);
                    Uri renamed = DocumentsContract.renameDocument(resolver, temporary, name);
                    if (!target.equals(renamed)) throw new IOException();
                    temporary = null;
                }
            } finally {
                if (temporary != null) {
                    try {
                        DocumentsContract.deleteDocument(resolver, temporary);
                    } catch (IOException | RuntimeException ignored) {
                        // Only our temporary file is eligible for cleanup, never a published package.
                    }
                }
            }
        }
        confirm(target, doc, rev, manifest, payload);
    }
}
