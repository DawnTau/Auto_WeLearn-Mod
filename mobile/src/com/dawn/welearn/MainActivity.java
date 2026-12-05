package com.dawn.welearn;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.KeyEvent;
import android.view.ViewGroup;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;

/**
 * WeLearn 控制台的手机壳。
 *
 * 全屏 WebView 指向云端控制台。首次启动弹原生输入框要令牌，
 * 之后靠 WebView 的 localStorage 记住，不再打扰。
 * 服务器端改页面，手机端不用重新装 APK。
 */
public class MainActivity extends Activity {

    /** 控制台地址，换服务器改这里 */
    private static final String START_URL = "http://8.166.116.54:8848/";

    private static final String PREFS = "cfg";
    private static final String KEY_TOKEN = "token";

    private WebView web;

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

        web.setWebChromeClient(new WebChromeClient());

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
        if (web != null) {
            web.setWebChromeClient(null);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
