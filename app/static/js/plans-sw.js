// 计划提醒 Service Worker：只处理通知点击，不做任何资源缓存。
self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("notificationclick", function (event) {
  var data = (event.notification && event.notification.data) || {};
  event.notification.close();

  if (event.action === "do" && data.action_url) {
    event.waitUntil(
      fetch(data.action_url, {
        method: "POST",
        credentials: "same-origin",
      }).catch(function () {
        // 网络异常时静默忽略
      })
    );
    return;
  }

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var client = list[i];
        if (client.url && client.url.indexOf(self.location.origin) === 0) {
          var focusPromise = typeof client.focus === "function" ? client.focus() : Promise.resolve(client);
          return focusPromise.then(function () {
            if (typeof client.navigate === "function" && new URL(client.url).pathname !== "/plans") {
              return client.navigate("/plans");
            }
            return client;
          });
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow("/plans");
      }
    })
  );
});
