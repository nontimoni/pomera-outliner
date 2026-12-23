package jp.nontimoni.pomera.mobile;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.Intent;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.window.OnBackInvokedDispatcher;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.nio.charset.CharacterCodingException;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class MainActivity extends Activity {
    private static final String PAGE = "https://appassets.androidplatform.net/index.html";
    private static final String CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; "
            + "frame-ancestors 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            + "img-src data:; font-src data:";
    private static final int OPEN = 1, SAVE = 2, FOLDER = 3;
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    // Keep sync serialized across activity instances, independently of manual imports/exports.
    private static final ExecutorService SYNC_IO = Executors.newSingleThreadExecutor();

    private WebView editor;
    private boolean loaded, busy;
    private String deferred, suggestedName;
    private File staged;
    private int picker;
    private SyncFolder sync;
    // An old WebView's request ID must never resolve a new WebView's Promise after process death.
    private long folderCall = -1;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        // One singleTask activity. Keep manuscript bytes out of intents and saved instance state.
        staged = new File(getCacheDir(), "pending-export");
        sync = new SyncFolder(getApplicationContext());
        if (state != null) {
            picker = state.getInt("picker");
            suggestedName = state.getString("suggestedName");
            busy = picker != 0;
        }
        if (picker != SAVE) IO.execute(staged::delete);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.ink));
        if (Build.VERSION.SDK_INT >= 30) fitInsets(root);
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::onBackPressed);
        }
        editor = new WebView(this);
        editor.setBackgroundColor(getColor(R.color.paper));
        editor.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        if (Build.VERSION.SDK_INT >= 30) {
            editor.setImportantForContentCapture(View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS);
        }
        editor.setSaveEnabled(false);
        configureEditor(editor);
        root.addView(editor);
        setContentView(root);
        editor.loadUrl(PAGE);
    }

    @SuppressWarnings("deprecation")
    private void fitInsets(FrameLayout root) {
        getWindow().setDecorFitsSystemWindows(false);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            Insets area = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            view.setPadding(area.left, area.top, area.right, area.bottom);
            return WindowInsets.CONSUMED;
        });
    }

    @SuppressWarnings("deprecation")
    private void configureEditor(WebView view) {
        WebSettings settings = view.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setBlockNetworkLoads(true);
        settings.setGeolocationEnabled(false);
        settings.setDomStorageEnabled(true);
        settings.setJavaScriptEnabled(true);
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                return true; // No page-initiated navigation.
            }

            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if (r.isForMainFrame() && PAGE.equals(r.getUrl().toString()) && "GET".equals(r.getMethod())) {
                    try {
                        return new WebResourceResponse("text/html", "UTF-8", 200, "OK",
                                Collections.singletonMap("Content-Security-Policy", CSP),
                                getAssets().open("index.html"));
                    } catch (IOException ignored) {
                        // Missing packaged asset: fail closed, never try a network request.
                    }
                }
                return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", null, null);
            }

            @Override public void onPageFinished(WebView v, String url) {
                if (editor != v || !PAGE.equals(url)) return;
                loaded = true;
                if (deferred != null) {
                    v.evaluateJavascript(deferred, null);
                    deferred = null;
                }
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onConsoleMessage(ConsoleMessage message) {
                return true; // Never forward editor contents to logcat.
            }
        });
        view.addJavascriptInterface(new AndroidFiles(), "AndroidFiles");
        view.addJavascriptInterface(new AndroidSync(), "AndroidSync");
    }

    public final class AndroidSync {
        @JavascriptInterface public void call(String json) {
            runOnUiThread(() -> {
                if (editor == null || isFinishing() || !PAGE.equals(editor.getUrl())) return;
                long deadline = SystemClock.elapsedRealtime() + 40000;
                SYNC_IO.execute(() -> processSync(json, deadline));
            });
        }
    }

    private void processSync(String json, long deadline) {
        final JSONObject request;
        final long id;
        try {
            request = new JSONObject(json);
            id = request.getLong("id");
            if (id < 0 || id > 9007199254740991L) return;
        } catch (JSONException | RuntimeException e) {
            return; // No valid callback ID.
        }
        if ("choose".equals(request.optString("op"))) {
            runOnUiThread(() -> {
                if (editor == null || isFinishing()) return;
                if (busy) {
                    editor.evaluateJavascript(syncResponse(id, SyncFolder.error(getString(R.string.busy))), null);
                    return;
                }
                busy = true;
                folderCall = id;
                showPicker(FOLDER, SyncFolder.picker());
            });
            return;
        }
        String callback = syncResponse(id, sync.execute(request, deadline));
        runOnUiThread(() -> {
            if (editor != null && !isFinishing()) editor.evaluateJavascript(callback, null);
        });
    }

    private static String syncResponse(long id, String json) {
        if (id < 0) return "window.mobileResume && window.mobileResume()";
        // All response data is JSON-encoded, including the two opaque manuscript strings.
        return "window.syncResponse && window.syncResponse(" + id + ","
                + json.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + ")";
    }

    public final class AndroidFiles {
        @JavascriptInterface public void open() {
            runOnUiThread(() -> startRequest(OPEN, null, null));
        }

        @JavascriptInterface public void save(String filename, String text) {
            runOnUiThread(() -> startRequest(SAVE, filename, text));
        }
    }

    private void startRequest(int operation, String filename, String text) {
        if (editor == null || isFinishing() || !PAGE.equals(editor.getUrl())) return;
        if (busy) {
            editor.evaluateJavascript(error(R.string.busy), null);
            return;
        }
        busy = true;
        if (operation == OPEN) {
            showPicker(OPEN, new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("*/*")
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false)
                    .putExtra(Intent.EXTRA_MIME_TYPES, new String[] {
                            "text/plain", "application/json", "text/json", "application/octet-stream" }));
            return;
        }

        // The picker can outlive our process. Stage in private cache until completion or cancellation.
        suggestedName = Documents.exportName(filename);
        IO.execute(() -> {
            try {
                Documents.stage(staged, text);
                runOnUiThread(() -> showPicker(SAVE, new Intent(Intent.ACTION_CREATE_DOCUMENT)
                        .setType(Documents.mime(suggestedName))
                        .putExtra(Intent.EXTRA_TITLE, suggestedName)));
            } catch (IOException | RuntimeException e) {
                staged.delete();
                complete(error(R.string.save_failed));
            }
        });
    }

    private void showPicker(int request, Intent intent) {
        if (isFinishing() || editor == null) return;
        picker = request;
        try {
            if (request != FOLDER) intent.addCategory(Intent.CATEGORY_OPENABLE);
            startActivityForResult(intent, request);
        } catch (RuntimeException e) {
            picker = 0;
            if (request == SAVE) IO.execute(staged::delete);
            complete(request == FOLDER
                    ? syncResponse(folderCall, SyncFolder.error(getString(R.string.picker_failed)))
                    : error(R.string.picker_failed));
        }
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt("picker", picker);
        if (picker == SAVE) state.putString("suggestedName", suggestedName);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != picker || (request != OPEN && request != SAVE && request != FOLDER)) return;
        picker = 0;
        Uri uri = data == null ? null : data.getData();
        if (request == FOLDER) {
            long id = folderCall;
            folderCall = -1;
            if (result == RESULT_CANCELED) {
                complete(syncResponse(id, "{\"ok\":false,\"cancelled\":true}"));
            } else if (result != RESULT_OK || uri == null) {
                complete(syncResponse(id, SyncFolder.error(getString(R.string.picker_failed))));
            } else {
                int flags = data.getFlags();
                SYNC_IO.execute(() -> complete(syncResponse(id, sync.choose(uri, flags))));
            }
            return;
        }
        if (result != RESULT_OK || uri == null || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme())) {
            if (request == SAVE) IO.execute(staged::delete);
            complete(result == RESULT_CANCELED ? "window.nativeCancelled()"
                    : error(request == SAVE ? R.string.save_failed : R.string.open_failed));
            return;
        }
        IO.execute(() -> processDocument(request, uri));
    }

    private void processDocument(int request, Uri uri) {
        ContentResolver resolver = getContentResolver();
        try {
            if (request == SAVE) {
                Documents.write(resolver, uri, staged);
                String name = Documents.displayName(resolver, uri, suggestedName);
                complete("window.nativeSaved(" + quote(name) + ")");
            } else {
                String name = Documents.displayName(resolver, uri, "");
                if (Documents.mime(name) == null) {
                    complete(error(R.string.bad_type));
                    return;
                }
                String contents = Documents.read(resolver, uri);
                complete("window.nativeOpened(" + quote(name) + "," + quote(contents) + ")");
            }
        } catch (Documents.InvalidDocument e) {
            complete(error(e.message));
        } catch (CharacterCodingException e) {
            complete(error(R.string.bad_encoding));
        } catch (IOException | RuntimeException e) {
            complete(error(request == SAVE ? R.string.save_failed : R.string.open_failed));
        } finally {
            if (request == SAVE) staged.delete();
        }
    }

    private static String quote(String text) {
        return JSONObject.quote(text).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
    }

    private String error(int id) {
        return "window.nativeError(" + quote(getString(id)) + ")";
    }

    private void complete(String callback) {
        runOnUiThread(() -> {
            if (editor == null || isFinishing()) return;
            busy = false;
            suggestedName = null;
            if (loaded) editor.evaluateJavascript(callback, null);
            else deferred = callback;
        });
    }

    @Override protected void onPause() {
        if (loaded) editor.evaluateJavascript("window.mobilePause && window.mobilePause()", null);
        super.onPause();
    }

    @Override protected void onResume() {
        super.onResume();
        if (loaded) editor.evaluateJavascript("window.mobileResume && window.mobileResume()", null);
    }

    @Override @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (!loaded) {
            super.onBackPressed();
            return;
        }
        editor.evaluateJavascript("!!(window.mobileBack && window.mobileBack())", handled -> {
            if (editor != null && !isFinishing() && !"true".equals(handled)) super.onBackPressed();
        });
    }

    @Override protected void onDestroy() {
        loaded = false;
        ViewGroup parent = (ViewGroup) editor.getParent();
        if (parent != null) parent.removeView(editor);
        editor.removeJavascriptInterface("AndroidFiles");
        editor.removeJavascriptInterface("AndroidSync");
        editor.destroy();
        editor = null;
        super.onDestroy();
    }
}
