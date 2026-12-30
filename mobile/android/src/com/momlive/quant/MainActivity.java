package com.momlive.quant;

import android.annotation.SuppressLint;
import android.Manifest;
import android.app.Activity;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.res.Configuration;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Iterator;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.GZIPInputStream;

public class MainActivity extends Activity {
    private static final String PREFS = "mom_quant";
    private static final int MAX_BODY = 8_000_000;
    private static final int MAX_APK = 80_000_000;
    private static final String UPDATE_HOST = "8.154.33.143";
    private static final String BOOK_HOST = "47.102.251.152";
    private static final String ACTION_INSTALL = "com.momlive.quant.INSTALL_RESULT";
    private static final int REQ_NOTIFY = 41;
    static volatile boolean foreground = false;
    private final ExecutorService worker = Executors.newCachedThreadPool();
    private final Handler main = new Handler(Looper.getMainLooper());
    private final AtomicBoolean updating = new AtomicBoolean(false);
    private WebView webView;
    private SharedPreferences prefs;
    private boolean barsReady = false;
    private String pendingUpdateId = "";
    private final BroadcastReceiver installReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null) {
                return;
            }
            int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
                if (confirm != null) {
                    confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    try {
                        startActivity(confirm);
                        notifyUpdate(pendingUpdateId, "install", "请在系统安装确认中点安装");
                    } catch (Exception exc) {
                        notifyUpdate(pendingUpdateId, "error", "无法打开安装确认");
                    }
                } else {
                    notifyUpdate(pendingUpdateId, "error", "系统没有给出安装确认");
                }
                return;
            }
            if (status == PackageInstaller.STATUS_SUCCESS) {
                notifyUpdate(pendingUpdateId, "done", "安装完成，请重新打开应用");
                return;
            }
            String message = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            if (message == null || message.trim().isEmpty()) {
                message = "安装没有完成";
            }
            notifyUpdate(pendingUpdateId, "error", message);
        }
    };

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        IntentFilter filter = new IntentFilter(ACTION_INSTALL);
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                registerReceiver(installReceiver, filter, Context.RECEIVER_NOT_EXPORTED);
            } else {
                registerReceiver(installReceiver, filter);
            }
        } catch (Throwable ignored) {
            try {
                registerReceiver(installReceiver, filter);
            } catch (Throwable ignoredAgain) {
            }
        }

        setupWebView();
        applySystemBars(prefs != null && "dark".equals(prefs.getString("theme", "light")));
        askNotifyPermission();
        maybeOpenRadar(getIntent());
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void setupWebView() {
        webView = new WebView(this);
        webView.setBackgroundColor(0xFFF3F5F8);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(false);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setMediaPlaybackRequiresUserGesture(true);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setFocusable(true);
        webView.setFocusableInTouchMode(true);
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return url == null || !url.startsWith("file:///android_asset/");
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                recoverWebView(view);
                return true;
            }

        });
        webView.addJavascriptInterface(new Bridge(), "MomNative");
        setContentView(webView);
        webView.loadUrl("file:///android_asset/index.html");
    }

    private void recoverWebView(WebView crashed) {
        try {
            if (crashed != null) {
                ViewGroup parent = (ViewGroup) crashed.getParent();
                if (parent != null) {
                    parent.removeView(crashed);
                }
                crashed.destroy();
            }
        } catch (Exception ignored) {
        }
        if (webView == crashed) {
            webView = null;
        }
        main.post(new Runnable() {
            @Override
            public void run() {
                setupWebView();
            }
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        maybeOpenRadar(intent);
    }

    @Override
    protected void onPause() {
        foreground = false;
        if (webView != null) {
            webView.onPause();
            webView.pauseTimers();
        }
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
        if (webView != null) {
            webView.onResume();
            webView.resumeTimers();
        }
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        if (webView != null) {
            webView.evaluateJavascript(
                "window.__onNativeResize && window.__onNativeResize(true)",
                null
            );
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null) {
            webView.evaluateJavascript(
                "(function(){return window.__onAndroidBack ? window.__onAndroidBack() : false;})()",
                value -> {
                    if (!"true".equals(value)) {
                        finish();
                    }
                }
            );
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        try {
            unregisterReceiver(installReceiver);
        } catch (Exception ignored) {
        }
        worker.shutdownNow();
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private void applySystemBars(boolean dark) {
        if (barsReady) {
            applyNavBar(dark);
            return;
        }
        try {
            Window window = getWindow();
            if (window == null) {
                return;
            }
            window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS);
            window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_NAVIGATION);
            window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
            if (Build.VERSION.SDK_INT >= 21) {
                window.setStatusBarColor(0xFFB42318);
                window.setNavigationBarColor(dark ? 0xFF171E27 : 0xFFF7F8FA);
            }
            View decor = window.getDecorView();
            int flags = decor.getSystemUiVisibility();
            flags &= ~View.SYSTEM_UI_FLAG_FULLSCREEN;
            flags &= ~View.SYSTEM_UI_FLAG_HIDE_NAVIGATION;
            flags &= ~View.SYSTEM_UI_FLAG_IMMERSIVE;
            flags &= ~View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY;
            flags &= ~View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN;
            flags &= ~View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
            flags &= ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
            if (Build.VERSION.SDK_INT >= 26) {
                if (dark) {
                    flags &= ~View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                } else {
                    flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                }
            }
            decor.setSystemUiVisibility(flags);
            barsReady = true;
        } catch (Throwable ignored) {
            barsReady = true;
        }
    }

    private void applyNavBar(boolean dark) {
        try {
            Window window = getWindow();
            if (window == null || Build.VERSION.SDK_INT < 21) {
                return;
            }
            window.setNavigationBarColor(dark ? 0xFF171E27 : 0xFFF7F8FA);
        } catch (Throwable ignored) {
        }
    }

    private void askNotifyPermission() {
        try {
            if (Build.VERSION.SDK_INT < 33) {
                return;
            }
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                return;
            }
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFY);
        } catch (Throwable ignored) {
        }
    }

    private void maybeOpenRadar(Intent intent) {
        if (intent == null || !intent.getBooleanExtra("open_radar", false) || webView == null) {
            return;
        }
        intent.removeExtra("open_radar");
        main.post(() -> {
            if (webView != null) {
                webView.evaluateJavascript("window.__openRadar && window.__openRadar()", null);
            }
        });
    }

    private void notifyUpdate(String id, String state, String detail) {
        final String script = "window.__onNativeUpdate && window.__onNativeUpdate("
            + jsonString(id) + ","
            + jsonString(state) + ","
            + jsonString(detail) + ")";
        main.post(() -> {
            if (webView != null) {
                webView.evaluateJavascript(script, null);
            }
        });
    }

    private final class Bridge {
        @JavascriptInterface
        public void save(String key, String value) {
            if (key == null || key.isEmpty()) {
                return;
            }
            prefs.edit().putString(key, value == null ? "" : value).apply();
            if ("theme".equals(key)) {
                final boolean dark = "dark".equals(value);
                main.post(new Runnable() {
                    @Override
                    public void run() {
                        applyNavBar(dark);
                    }
                });
            }
        }

        @JavascriptInterface
        public String load(String key) {
            if (key == null || key.isEmpty()) {
                return "";
            }
            return prefs.getString(key, "");
        }

        @JavascriptInterface
        public String version() {
            try {
                PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
                long code = Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
                String name = info.versionName == null ? String.valueOf(code) : info.versionName;
                return "{\"versionCode\":" + code + ",\"versionName\":" + jsonString(name) + "}";
            } catch (Exception exc) {
                return "{\"versionCode\":0,\"versionName\":\"未标明\"}";
            }
        }

        @JavascriptInterface
        public void http(String id, String method, String url, String headersJson, String body) {
            worker.execute(() -> {
                HttpResult result = request(method, url, headersJson, body);
                String script = "window.__onNativeHttp("
                    + jsonString(id) + ","
                    + result.status + ","
                    + jsonString(result.body) + ")";
                main.post(() -> {
                    if (webView != null) {
                        webView.evaluateJavascript(script, null);
                    }
                });
            });
        }

        @JavascriptInterface
        public void startRadar() {
            askNotifyPermission();
            Intent intent = new Intent(MainActivity.this, RadarService.class);
            try {
                if (Build.VERSION.SDK_INT >= 26) {
                    startForegroundService(intent);
                } else {
                    startService(intent);
                }
            } catch (Throwable ignored) {
                try {
                    startService(intent);
                } catch (Throwable ignoredAgain) {
                }
            }
        }

        @JavascriptInterface
        public void stopRadar() {
            Intent intent = new Intent(MainActivity.this, RadarService.class);
            intent.setAction(RadarService.ACTION_STOP);
            try {
                startService(intent);
            } catch (Exception ignored) {
            }
            stopService(new Intent(MainActivity.this, RadarService.class));
        }

        @JavascriptInterface
        public void radarNote(String seq) {
            if (seq == null || seq.isEmpty()) {
                return;
            }
            prefs.edit().putString("radar_seq", seq).apply();
        }

        @JavascriptInterface
        public void installUpdate(String id, String url, String sha256, String sizeText) {
            if (!updating.compareAndSet(false, true)) {
                notifyUpdate(id, "error", "正在更新，请稍候");
                return;
            }
            pendingUpdateId = id == null ? "" : id;
            worker.execute(() -> {
                try {
                    runUpdate(pendingUpdateId, url, sha256, sizeText);
                } finally {
                    updating.set(false);
                }
            });
        }
    }

    private static final class HttpResult {
        final int status;
        final String body;

        HttpResult(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    private HttpResult request(String method, String url, String headersJson, String body) {
        HttpURLConnection connection = null;
        try {
            URL target = new URL(url);
            if (!allowedHost(target)) {
                return new HttpResult(0, "{\"ok\":false,\"error\":\"拒绝访问这个地址\"}");
            }
            connection = (HttpURLConnection) target.openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(20000);
            connection.setReadTimeout(20000);
            connection.setRequestMethod(method == null || method.isEmpty() ? "GET" : method.toUpperCase());
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("Accept-Encoding", "gzip");
            connection.setRequestProperty("User-Agent", "mom-live-desk-mobile/3");
            if (headersJson != null && !headersJson.isEmpty()) {
                JSONObject headers = new JSONObject(headersJson);
                Iterator<String> keys = headers.keys();
                while (keys.hasNext()) {
                    String key = keys.next();
                    connection.setRequestProperty(key, headers.optString(key, ""));
                }
            }
            boolean hasBody = body != null && !body.isEmpty()
                && !"GET".equalsIgnoreCase(connection.getRequestMethod());
            if (hasBody) {
                byte[] payload = body.getBytes(StandardCharsets.UTF_8);
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                connection.setFixedLengthStreamingMode(payload.length);
                try (OutputStream out = connection.getOutputStream()) {
                    out.write(payload);
                }
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            String encoding = connection.getContentEncoding();
            if (stream != null && encoding != null && encoding.toLowerCase().contains("gzip")) {
                stream = new GZIPInputStream(stream);
            }
            String text = readAll(stream);
            return new HttpResult(status, text);
        } catch (Exception exc) {
            String message = exc.getMessage() == null ? "无法连接投研系统" : exc.getMessage();
            return new HttpResult(0, "{\"ok\":false,\"error\":" + jsonString(message) + "}");
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private boolean allowedHost(URL target) {
        if (target == null || !"https".equalsIgnoreCase(target.getProtocol())) {
            return false;
        }
        String host = target.getHost() == null ? "" : target.getHost();
        return UPDATE_HOST.equals(host) || BOOK_HOST.equals(host);
    }

    private void runUpdate(String id, String url, String sha256, String sizeText) {
        File apk = new File(getCacheDir(), "mom-quant-update.apk");
        try {
            URL target = new URL(url == null ? "" : url.trim());
            String path = target.getPath() == null ? "" : target.getPath();
            String host = target.getHost() == null ? "" : target.getHost();
            if (!UPDATE_HOST.equals(host) || !"https".equalsIgnoreCase(target.getProtocol()) || target.getUserInfo() != null || target.getPort() != -1 && target.getPort() != 443) {
                notifyUpdate(id, "error", "安装包地址不在更新服务器上");
                return;
            }
            if (!path.startsWith("/app/mobile/") || !path.toLowerCase().endsWith(".apk") || path.contains("..")) {
                notifyUpdate(id, "error", "安装包地址不正确");
                return;
            }
            String digest = sha256 == null ? "" : sha256.trim().toLowerCase();
            if (digest.length() != 64) {
                notifyUpdate(id, "error", "版本信息缺少安装包校验");
                return;
            }
            for (int i = 0; i < digest.length(); i++) {
                char ch = digest.charAt(i);
                if ((ch < '0' || ch > '9') && (ch < 'a' || ch > 'f')) {
                    notifyUpdate(id, "error", "版本信息缺少安装包校验");
                    return;
                }
            }
            long expected = 0;
            try {
                expected = Long.parseLong(sizeText == null ? "0" : sizeText.trim());
            } catch (NumberFormatException ignored) {
                expected = 0;
            }
            if (expected < 1 || expected > MAX_APK) {
                notifyUpdate(id, "error", "安装包大小不正确");
                return;
            }
            if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
                Intent settings = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES);
                settings.setData(Uri.parse("package:" + getPackageName()));
                settings.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(settings);
                notifyUpdate(id, "error", "请允许安装未知应用，然后再点下载并安装");
                return;
            }
            notifyUpdate(id, "progress", "正在下载安装包…");
            downloadApk(id, target.toString(), apk, expected);
            notifyUpdate(id, "progress", "正在校验安装包…");
            if (apk.length() != expected) {
                apk.delete();
                notifyUpdate(id, "error", "安装包大小与版本信息不一致");
                return;
            }
            String actual = sha256File(apk);
            if (!digest.equals(actual)) {
                apk.delete();
                notifyUpdate(id, "error", "安装包校验失败，请重试");
                return;
            }
            notifyUpdate(id, "progress", "正在打开安装…");
            installApk(apk);
        } catch (Exception exc) {
            if (apk.exists()) {
                apk.delete();
            }
            String message = exc.getMessage() == null ? "更新失败" : exc.getMessage();
            notifyUpdate(id, "error", message);
        }
    }

    private void downloadApk(String id, String url, File dest, long expected) throws Exception {
        HttpURLConnection connection = null;
        File tmp = new File(dest.getAbsolutePath() + ".part");
        try {
            connection = (HttpURLConnection) new URL(url).openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(20000);
            connection.setReadTimeout(60000);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("Accept", "application/vnd.android.package-archive");
            connection.setRequestProperty("Accept-Encoding", "identity");
            connection.setRequestProperty("User-Agent", "mom-live-desk-mobile/3");
            int status = connection.getResponseCode();
            if (status != 200) {
                throw new Exception("无法下载安装包（HTTP " + status + "）");
            }
            long total = connection.getContentLengthLong();
            if (total > 0 && total != expected) {
                throw new Exception("安装包大小与版本信息不一致");
            }
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long written = 0;
            int lastPct = -1;
            try (InputStream in = connection.getInputStream(); FileOutputStream out = new FileOutputStream(tmp)) {
                byte[] buffer = new byte[16384];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    written += read;
                    if (written > MAX_APK || written > expected) {
                        throw new Exception("安装包过大");
                    }
                    digest.update(buffer, 0, read);
                    out.write(buffer, 0, read);
                    int pct = expected > 0 ? (int) Math.min(99, written * 100 / expected) : 0;
                    if (pct >= lastPct + 5) {
                        lastPct = pct;
                        notifyUpdate(id, "progress", "正在下载安装包 " + pct + "%");
                    }
                }
            }
            if (written != expected) {
                throw new Exception("安装包下载不完整");
            }
            if (dest.exists() && !dest.delete()) {
                throw new Exception("无法写入安装包");
            }
            if (!tmp.renameTo(dest)) {
                throw new Exception("无法保存安装包");
            }
        } finally {
            if (tmp.exists()) {
                tmp.delete();
            }
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static String sha256File(File file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] buffer = new byte[16384];
            int read;
            while ((read = in.read(buffer)) != -1) {
                digest.update(buffer, 0, read);
            }
        }
        byte[] hash = digest.digest();
        StringBuilder out = new StringBuilder(hash.length * 2);
        for (byte value : hash) {
            out.append(String.format("%02x", value));
        }
        return out.toString();
    }

    private void installApk(File apk) throws Exception {
        PackageInstaller installer = getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
            PackageInstaller.SessionParams.MODE_FULL_INSTALL
        );
        params.setAppPackageName(getPackageName());
        int sessionId = installer.createSession(params);
        PackageInstaller.Session session = installer.openSession(sessionId);
        try (OutputStream out = session.openWrite("mom-quant", 0, apk.length());
             FileInputStream in = new FileInputStream(apk)) {
            byte[] buffer = new byte[16384];
            int read;
            while ((read = in.read(buffer)) != -1) {
                out.write(buffer, 0, read);
            }
            session.fsync(out);
        }
        Intent callback = new Intent(ACTION_INSTALL);
        callback.setPackage(getPackageName());
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 31) {
            flags |= PendingIntent.FLAG_MUTABLE;
        }
        PendingIntent pending = PendingIntent.getBroadcast(this, sessionId, callback, flags);
        session.commit(pending.getIntentSender());
        session.close();
    }

    private static String readAll(InputStream stream) throws Exception {
        if (stream == null) {
            return "";
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int read;
        int total = 0;
        while ((read = stream.read(buffer)) != -1) {
            total += read;
            if (total > MAX_BODY) {
                break;
            }
            out.write(buffer, 0, read);
        }
        stream.close();
        return out.toString("UTF-8");
    }

    private static String jsonString(String value) {
        if (value == null) {
            return "\"\"";
        }
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            switch (ch) {
                case '"':
                    out.append("\\\"");
                    break;
                case '\\':
                    out.append("\\\\");
                    break;
                case '\n':
                    out.append("\\n");
                    break;
                case '\r':
                    out.append("\\r");
                    break;
                case '\t':
                    out.append("\\t");
                    break;
                default:
                    if (ch < 0x20) {
                        out.append(String.format("\\u%04x", (int) ch));
                    } else {
                        out.append(ch);
                    }
            }
        }
        out.append('"');
        return out.toString();
    }
}
