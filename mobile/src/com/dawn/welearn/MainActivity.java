package com.dawn.welearn;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.MediaStore;
import android.text.InputType;
import android.view.KeyEvent;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;

import java.io.File;
import java.io.FileOutputStream;

/**
 * WeLearn 控制台的手机壳。
 *
 * 全屏 WebView 指向云端控制台。首次启动弹原生输入框要令牌，
 * 之后靠 WebView 的 localStorage 记住，不再打扰。
 *
 * 注意：WebView 里的 <input type="file"> 必须由宿主实现 onShowFileChooser，
 * 否则点「图片」「拍照」不会有任何反应。
 */
public class MainActivity extends Activity {

    /** 控制台地址，换服务器改这里 */
    private static final String START_URL = "http://8.166.116.54:8848/";

    private static final String PREFS = "cfg";
    private static final String KEY_TOKEN = "token";

    private static final int REQ_FILE = 1001;

    private WebView web;
    private ValueCallback<Uri[]> filePathCallback;
    private Uri cameraUri;          // 拍照输出（MediaStore 记录）
    private File cameraFile;        // 缩略图兜底用

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        web = new WebView(this);
        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);          // 控制台全靠 JS
        s.setDomStorageEnabled(true);          // 令牌存在 localStorage，必须开
        s.setDatabaseEnabled(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                String host = u.getHost() == null ? "" : u.getHost();
                if (!host.isEmpty() && !host.equals(Uri.parse(START_URL).getHost())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, u));
                    } catch (Exception ignored) { }
                    return true;
                }
                return false;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !request.isForMainFrame()) return;
                view.loadDataWithBaseURL(null, errorPage(), "text/html", "UTF-8", null);
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            /** 关键：不实现这个，页面里的 <input type=file> 点了没反应 */
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                    filePathCallback = null;
                }
                filePathCallback = callback;

                Intent pick = new Intent(Intent.ACTION_GET_CONTENT);
                pick.addCategory(Intent.CATEGORY_OPENABLE);
                pick.setType("image/*");

                Intent chooser = Intent.createChooser(pick, "选择图片");

                // 带 capture 的 input：把相机也放进选择器
                boolean wantCamera = false;
                try {
                    wantCamera = params != null && params.isCaptureEnabled();
                } catch (Throwable ignored) { }

                if (wantCamera) {
                    Intent shot = buildCameraIntent();
                    if (shot != null) {
                        chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, new Intent[]{ shot });
                    }
                }

                try {
                    startActivityForResult(chooser, REQ_FILE);
                } catch (Exception e) {
                    filePathCallback = null;
                    return false;
                }
                return true;
            }
        });

        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);

        if (savedInstanceState != null) {
            web.restoreState(savedInstanceState);
            return;
        }

        String saved = sp.getString(KEY_TOKEN, "");
        if (saved.isEmpty()) {
            askToken(sp);
        } else {
            // 令牌已在 localStorage 里，直接开
            web.loadUrl(START_URL);
        }
    }

    /** 构造拍照 Intent：优先输出到 MediaStore（全尺寸），失败则退回缩略图 */
    private Intent buildCameraIntent() {
        cameraUri = null;
        cameraFile = null;
        try {
            ContentValues v = new ContentValues();
            v.put(MediaStore.Images.Media.DISPLAY_NAME, "awl_" + System.currentTimeMillis() + ".jpg");
            v.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
            Uri out = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, v);
            if (out != null) {
                cameraUri = out;
                Intent i = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
                i.putExtra(MediaStore.EXTRA_OUTPUT, out);
                i.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                return i;
            }
        } catch (Throwable ignored) {
            // 老系统没存储权限时会走到这里
        }
        // 兜底：不带 EXTRA_OUTPUT，拿回缩略图
        try {
            return new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        } catch (Throwable e) {
            return null;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != REQ_FILE) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }

        Uri[] result = null;
        if (resultCode == RESULT_OK) {
            if (data != null && data.getData() != null) {
                result = new Uri[]{ data.getData() };          // 相册/文件
            } else if (cameraUri != null) {
                result = new Uri[]{ cameraUri };               // 相机（全尺寸）
            } else if (data != null && data.getExtras() != null
                    && data.getExtras().get("data") instanceof Bitmap) {
                // 相机缩略图兜底：落到缓存文件再回传
                Bitmap bmp = (Bitmap) data.getExtras().get("data");
                try {
                    File f = new File(getCacheDir(), "cam_" + System.currentTimeMillis() + ".jpg");
                    FileOutputStream fos = new FileOutputStream(f);
                    bmp.compress(Bitmap.CompressFormat.JPEG, 90, fos);
                    fos.close();
                    cameraFile = f;
                    result = new Uri[]{ Uri.fromFile(f) };
                } catch (Exception ignored) { }
            }
        }

        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(result);
            filePathCallback = null;
        }
        cameraUri = null;
        super.onActivityResult(requestCode, resultCode, data);
    }

    /** 首次使用：原生输入框要令牌，避免 WebView 里那个丑的 JS prompt */
    private void askToken(final SharedPreferences sp) {
        final EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setHint("粘贴访问令牌");
        input.setInputType(InputType.TYPE_CLASS_TEXT);

        new AlertDialog.Builder(this)
                .setTitle("首次使用")
                .setMessage("输入访问令牌（部署时打印的那串 24 位字符），只需填一次")
                .setView(input)
                .setCancelable(false)
                .setPositiveButton("保存并进入", (d, w) -> {
                    String t = input.getText().toString().trim();
                    if (t.isEmpty()) {
                        askToken(sp);
                        return;
                    }
                    sp.edit().putString(KEY_TOKEN, t).apply();
                    // 带上令牌首开，页面会存进 localStorage 并把参数抹掉
                    web.loadUrl(START_URL + "?token=" + Uri.encode(t));
                })
                .setNegativeButton("退出", (d, w) -> finish())
                .show();
    }

    /** 断网/服务器没开时的兜底页 */
    private String errorPage() {
        return "<!doctype html><html><head><meta charset='utf-8'>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1,viewport-fit=cover'>"
                + "<style>"
                + "html,body{height:100%;margin:0}"
                + "body{font-family:-apple-system,'Microsoft YaHei',sans-serif;background:#f6f7f9;color:#20242a;"
                + "display:flex;align-items:center;justify-content:center;text-align:center}"
                + "h3{margin:0 0 8px;font-size:17px}"
                + "p{margin:0;color:#6b7280;font-size:13px}"
                + "a{display:inline-block;margin-top:20px;background:#2f7d32;color:#fff;"
                + "padding:12px 28px;border-radius:8px;text-decoration:none;font-size:15px}"
                + "</style></head><body><div>"
                + "<h3>连不上服务器</h3>"
                + "<p>检查手机网络，或确认云端服务在运行</p>"
                + "<a href='" + START_URL + "'>重新加载</a>"
                + "</div></body></html>";
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (web != null) web.saveState(outState);
    }

    @Override
    protected void onDestroy() {
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (web != null) {
            web.setWebChromeClient(null);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
