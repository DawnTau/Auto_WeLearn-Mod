/* WeLearn 控制台 Service Worker
 *
 * 策略：
 *   - 只处理 GET；/api/ 和 /health 一律直连，绝不缓存（任务状态必须实时）
 *   - 静态壳（页面/图标/manifest）网络优先，成功就更新缓存
 *   - 断网时回退到缓存的壳，并让页面自己显示「连接已断开」
 *
 * 注意：Service Worker 只在 HTTPS 或 localhost 下注册成功。
 * 用 http://IP:8848 打开时注册会失败，但「添加到主屏幕」仍然可用，
 * 只是没有离线缓存。要完整 PWA 需要 HTTPS。
 */
const CACHE = 'awl-shell-v3';
const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-180.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => c.addAll(SHELL))
      .catch(() => {})            // 单个资源失败不阻塞安装
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // 接口不缓存
  if (url.pathname.startsWith('/api/') || url.pathname === '/health') return;

  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res && res.status === 200 && res.type === 'basic') {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
        }
        return res;
      })
      .catch(() =>
        caches.match(req).then((hit) => hit || caches.match('/'))
      )
  );
});
