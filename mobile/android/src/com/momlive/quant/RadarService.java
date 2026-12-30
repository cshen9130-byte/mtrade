package com.momlive.quant;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.GZIPInputStream;

public class RadarService extends Service {
    public static final String ACTION_STOP = "com.momlive.quant.RADAR_STOP";
    private static final String PREFS = "mom_quant";
    private static final String CHANNEL_WATCH = "radar_watch";
    private static final String CHANNEL_ALERT = "radar_alert";
    private static final String BOOK_HOST = "47.102.251.152";
    private static final int WATCH_ID = 17;
    private final AtomicBoolean running = new AtomicBoolean(false);
    private Thread worker;

    @Override
    public void onCreate() {
        super.onCreate();
        ensureChannels();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        startWatch();
        if (running.compareAndSet(false, true)) {
            worker = new Thread(this::loop, "radar-watch");
            worker.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running.set(false);
        if (worker != null) {
            worker.interrupt();
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void startWatch() {
        Notification notification = watchNotification();
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(WATCH_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(WATCH_ID, notification);
            }
        } catch (Throwable ignored) {
            try {
                startForeground(WATCH_ID, notification);
            } catch (Throwable ignoredAgain) {
            }
        }
    }

    private void loop() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        while (running.get()) {
            String token = prefs.getString("token", "");
            if (token == null || token.isEmpty()) {
                stopSelf();
                return;
            }
            int after = 0;
            try {
                after = Integer.parseInt(prefs.getString("radar_seq", "0"));
            } catch (Exception ignored) {
                after = 0;
            }
            try {
                JSONObject payload = waitRadar(token, after);
                if (payload == null) {
                    sleepQuiet(4000);
                    continue;
                }
                if (payload.optBoolean("unauthorized", false)) {
                    stopSelf();
                    return;
                }
                JSONArray events = payload.optJSONArray("events");
                int seq = payload.optInt("seq", after);
                if (events != null && events.length() > 0) {
                    JSONObject last = events.optJSONObject(events.length() - 1);
                    if (last != null) {
                        if (!MainActivity.foreground) {
                            showAlert(last);
                        }
                        seq = Math.max(seq, last.optInt("seq", seq));
                    }
                    prefs.edit().putString("radar_seq", String.valueOf(seq)).apply();
                } else if (seq > after) {
                    prefs.edit().putString("radar_seq", String.valueOf(seq)).apply();
                }
                sleepQuiet(1000);
            } catch (Exception ignored) {
                sleepQuiet(5000);
            }
        }
    }

    private JSONObject waitRadar(String token, int after) throws Exception {
        URL url = new URL("https://" + BOOK_HOST + "/api/radar/wait?after=" + after);
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(20000);
            connection.setReadTimeout(60000);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("Accept-Encoding", "gzip");
            connection.setRequestProperty("Authorization", "Bearer " + token);
            connection.setRequestProperty("User-Agent", "mom-live-desk-mobile/3");
            int status = connection.getResponseCode();
            if (status == 401) {
                JSONObject denied = new JSONObject();
                denied.put("unauthorized", true);
                return denied;
            }
            InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            String encoding = connection.getContentEncoding();
            if (stream != null && encoding != null && encoding.toLowerCase().contains("gzip")) {
                stream = new GZIPInputStream(stream);
            }
            String text = readAll(stream);
            if (status != 200) {
                return null;
            }
            return new JSONObject(text);
        } finally {
            connection.disconnect();
        }
    }

    private void showAlert(JSONObject event) {
        String title = "边际雷达";
        String body = event.optString("summary", "发现风贡越线");
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        open.putExtra("open_radar", true);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 31) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pending = PendingIntent.getActivity(this, 21, open, flags);
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(this, CHANNEL_ALERT)
            : new Notification.Builder(this);
        builder.setSmallIcon(android.R.drawable.stat_notify_error)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new Notification.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setContentIntent(pending)
            .setDefaults(Notification.DEFAULT_ALL);
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) {
            manager.notify(1000 + (event.optInt("seq", 1) % 100000), builder.build());
        }
    }

    private Notification watchNotification() {
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 31) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pending = PendingIntent.getActivity(this, 22, open, flags);
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(this, CHANNEL_WATCH)
            : new Notification.Builder(this);
        builder.setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("边际雷达监测中")
            .setContentText("后台只等服务器越线提醒，不再拉整本账")
            .setContentIntent(pending)
            .setOngoing(true);
        return builder.build();
    }

    private void ensureChannels() {
        if (Build.VERSION.SDK_INT < 26) {
            return;
        }
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) {
            return;
        }
        NotificationChannel watch = new NotificationChannel(
            CHANNEL_WATCH, "边际雷达监测", NotificationManager.IMPORTANCE_LOW
        );
        watch.setDescription("应用在后台时保持越线监测");
        NotificationChannel alert = new NotificationChannel(
            CHANNEL_ALERT, "边际雷达提醒", NotificationManager.IMPORTANCE_HIGH
        );
        alert.setDescription("品种或板块风贡越过预警线");
        manager.createNotificationChannel(watch);
        manager.createNotificationChannel(alert);
    }

    private void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    private static String readAll(InputStream stream) throws Exception {
        if (stream == null) {
            return "";
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int read;
        while ((read = stream.read(buffer)) != -1) {
            out.write(buffer, 0, read);
            if (out.size() > 200_000) {
                break;
            }
        }
        stream.close();
        return out.toString("UTF-8");
    }
}
