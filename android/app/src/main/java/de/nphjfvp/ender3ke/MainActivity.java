package de.nphjfvp.ender3ke;

import android.Manifest;
import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.Settings;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import androidx.core.content.FileProvider;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;

/** Hülle um die Web-Oberfläche (assets/index.html) plus Funktionen, die nur nativ gehen. */
public class MainActivity extends Activity {
    private static final String CHANNEL = "ke_alarm";
    private WebView web;
    private File pendingApk;
    private boolean waitingForInstallPermission;
    private int notificationId = 1;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if ("http".equals(uri.getScheme()) || "https".equals(uri.getScheme())) {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));  // Links (Wiki) im Browser öffnen
                    return true;
                }
                return false;
            }
        });
        web.addJavascriptInterface(new Bridge(), "Android");
        web.loadUrl("file:///android_asset/index.html");
        // WebView ignoriert eigenes Padding – darum Rahmen drumherum, der den Platz der Systemleisten freihält
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(15, 19, 23));   // dunkles Grundthema der Oberfläche
        root.addView(web, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        setContentView(root);
        if (Build.VERSION.SDK_INT >= 30) {
            // Ab Android 15 zeichnet die App unter Status- und Navigationsleiste: Platz freihalten
            root.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return WindowInsets.CONSUMED;
            });
            // helle Symbole (Standard) auf dunklem Grund
            int light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                    | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
            getWindow().getInsetsController().setSystemBarsAppearance(0, light);
        }

        NotificationChannel ch = new NotificationChannel(CHANNEL, "Druckerfehler und Alarme",
                NotificationManager.IMPORTANCE_HIGH);
        getSystemService(NotificationManager.class).createNotificationChannel(ch);
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (waitingForInstallPermission) {  // zurück aus den Einstellungen "Unbekannte Apps installieren"
            waitingForInstallPermission = false;
            installPending();
        }
    }

    @Override
    protected void onDestroy() {
        stopService(new Intent(this, MonitorService.class));
        web.destroy();
        super.onDestroy();
    }

    private void js(String code) {
        runOnUiThread(() -> web.evaluateJavascript(code, null));
    }

    // ---------------- Selbst-Update ----------------
    private void downloadAndInstall(String url) {
        try {
            File dir = new File(getExternalFilesDir(null), "updates");
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Ordner für Update nicht anlegbar");
            File apk = new File(dir, "update.apk");
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setInstanceFollowRedirects(true);  // GitHub leitet auf den Download-Server weiter
            c.setConnectTimeout(15000);
            c.setReadTimeout(60000);
            if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
            long total = c.getContentLengthLong();
            long done = 0;
            int lastPct = -1;
            try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(apk)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                    done += n;
                    int pct = total > 0 ? (int) (done * 100 / total) : 0;
                    if (pct >= lastPct + 5) {
                        lastPct = pct;
                        js("onUpdateProgress(" + pct + ")");
                    }
                }
            }
            if (done < 100_000) throw new IOException("Download unvollständig");
            pendingApk = apk;
            runOnUiThread(this::installPending);
        } catch (Exception e) {
            js("onUpdateError(" + JSONObject.quote(String.valueOf(e.getMessage())) + ")");
        }
    }

    private void installPending() {
        if (pendingApk == null) return;
        if (!getPackageManager().canRequestPackageInstalls()) {
            waitingForInstallPermission = true;
            startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + getPackageName())));
            js("onUpdateError('Bitte \"Aus dieser Quelle zulassen\" einschalten und zurück zur App')");
            return;
        }
        Uri uri = FileProvider.getUriForFile(this, getPackageName() + ".files", pendingApk);
        Intent i = new Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(i);
    }

    /** Wird im JavaScript als window.Android angeboten. */
    private class Bridge {
        @JavascriptInterface
        public String version() {
            return BuildConfig.VERSION_NAME;
        }

        @JavascriptInterface
        public void notify(String title, String text) {
            PendingIntent open = PendingIntent.getActivity(MainActivity.this, 0,
                    new Intent(MainActivity.this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                    PendingIntent.FLAG_IMMUTABLE);
            Notification n = new Notification.Builder(MainActivity.this, CHANNEL)
                    .setSmallIcon(android.R.drawable.stat_notify_error)
                    .setContentTitle(title)
                    .setContentText(text)
                    .setStyle(new Notification.BigTextStyle().bigText(text))
                    .setContentIntent(open)
                    .setAutoCancel(true)
                    .build();
            getSystemService(NotificationManager.class).notify(notificationId++, n);
        }

        @JavascriptInterface
        public void vibrate() {
            Vibrator v = getSystemService(Vibrator.class);
            if (v != null) v.vibrate(VibrationEffect.createOneShot(400, VibrationEffect.DEFAULT_AMPLITUDE));
        }

        @JavascriptInterface
        public void keepScreenOn(boolean on) {
            runOnUiThread(() -> {
                if (on) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            });
        }

        /** Hintergrunddienst: hält App, CPU und WLAN wach, solange der Drucker überwacht wird. */
        @JavascriptInterface
        public void monitor(boolean on) {
            Intent svc = new Intent(MainActivity.this, MonitorService.class);
            if (on) startForegroundService(svc);
            else stopService(svc);
        }

        @JavascriptInterface
        public void share(String text) {
            Intent send = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text);
            startActivity(Intent.createChooser(send, "Protokoll teilen"));
        }

        @JavascriptInterface
        public void installUpdate(String url) {
            if (!url.toLowerCase(Locale.ROOT).startsWith("https://github.com/nphjfvp/ender3ke-monitor/releases/download/")) {  // nur eigene Releases (GitHub schreibt den Repo-Namen groß)
                js("onUpdateError('Ungültige Download-Adresse')");
                return;
            }
            new Thread(() -> downloadAndInstall(url)).start();
        }
    }
}
