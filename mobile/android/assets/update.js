/* In-app APK update, same check / download / install flow as desktop 设置 → 更新. */
(function (root) {
  const C = root.MomCore;
  const VERSION_PATH = "/app/mobile/version.json";
  const APK_PREFIX = "/app/mobile/";
  const LOCAL_FALLBACK = { versionCode: 8, versionName: "2.1.5" };

  const state = {
    local: LOCAL_FALLBACK,
    remote: null,
    busy: false,
    status: "",
  };

  const pending = {};
  let seq = 0;
  root.__onNativeUpdate = function (id, phase, detail) {
    const waiter = pending[id];
    if (phase === "progress" || phase === "install") {
      state.status = detail || "";
      paint();
      return;
    }
    if (!waiter) {
      state.status = detail || "";
      paint();
      return;
    }
    delete pending[id];
    waiter({ phase: phase, detail: detail || "" });
  };

  function nativeReady() {
    return typeof root.MomNative !== "undefined" && typeof root.MomNative.installUpdate === "function";
  }

  function autoEnabled() {
    const saved = C.storeLoad("update_auto");
    if (saved === "0") return false;
    if (saved === "1") return true;
    return true;
  }

  function setAuto(enabled) {
    C.storeSave("update_auto", enabled ? "1" : "0");
  }

  async function localVersion() {
    if (typeof root.MomNative !== "undefined" && typeof root.MomNative.version === "function") {
      try {
        const parsed = JSON.parse(root.MomNative.version() || "{}");
        const code = Number(parsed.versionCode);
        const name = typeof parsed.versionName === "string" ? parsed.versionName.trim() : "";
        if (Number.isInteger(code) && code > 0) {
          state.local = { versionCode: code, versionName: name || String(code) };
          return state.local;
        }
      } catch (exc) {}
    }
    try {
      const response = await fetch("version.json?t=" + Date.now());
      if (response.ok) {
        const parsed = await response.json();
        const code = Number(parsed.versionCode);
        const name = typeof parsed.versionName === "string" ? parsed.versionName.trim() : "";
        if (Number.isInteger(code) && code > 0) {
          state.local = { versionCode: code, versionName: name || String(code) };
          return state.local;
        }
      }
    } catch (exc) {}
    state.local = LOCAL_FALLBACK;
    return state.local;
  }

  function apkUrl(raw) {
    let parsed;
    try {
      parsed = new URL(String(raw || "").trim(), C.SITE);
    } catch (exc) {
      throw new Error("安装包地址不正确");
    }
    if (parsed.protocol !== "https:" || parsed.hostname !== "8.154.33.143") {
      throw new Error("安装包地址不在更新服务器上");
    }
    if (parsed.username || parsed.password || (parsed.port && parsed.port !== "443")) {
      throw new Error("安装包地址不正确");
    }
    const path = decodeURIComponent(parsed.pathname || "");
    if (!path.startsWith(APK_PREFIX) || !path.toLowerCase().endsWith(".apk") || path.split("/").indexOf("..") >= 0) {
      throw new Error("安装包地址不正确");
    }
    return "https://8.154.33.143" + path;
  }

  async function fetchRemote() {
    const result = await C.request("GET", C.SITE + VERSION_PATH + "?t=" + Date.now(), { Accept: "application/json" }, "");
    if (!result.status) throw new Error("无法连接更新服务器");
    if (result.status === 404) throw new Error("更新服务器上还没有安装包");
    if (result.status !== 200) throw new Error("无法读取版本信息（HTTP " + result.status + "）");
    const data = C.parseBody(result.body);
    const code = Number(data.versionCode);
    if (!Number.isInteger(code) || code < 1) throw new Error("服务器上的版本信息不完整");
    const name = typeof data.versionName === "string" && data.versionName.trim() ? data.versionName.trim() : String(code);
    const notes = typeof data.notes === "string" ? data.notes.trim() : "";
    const size = Number(data.size);
    const digest = typeof data.sha256 === "string" ? data.sha256.trim().toLowerCase() : "";
    const url = typeof data.url === "string" ? data.url.trim() : "";
    return {
      versionCode: code,
      versionName: name,
      notes: notes,
      url: url,
      size: Number.isInteger(size) ? size : 0,
      sha256: digest,
    };
  }

  function isNewer(remote) {
    return remote && remote.versionCode > state.local.versionCode;
  }

  function canInstall(remote) {
    if (!isNewer(remote)) return "已是最新版本";
    if (!remote.url || !remote.sha256 || !remote.size) return "新版本已登记，安装包还未上传";
    if (!/^[a-f0-9]{64}$/.test(remote.sha256)) return "版本信息缺少安装包校验";
    if (remote.size > 80 * 1024 * 1024) return "安装包过大";
    try {
      apkUrl(remote.url);
    } catch (exc) {
      return exc.message || "安装包地址不正确";
    }
    return "";
  }

  function paint() {
    const current = C.$("update-current");
    if (!current) return;
    current.textContent = state.local.versionName + "（" + state.local.versionCode + "）";
    const remote = C.$("update-remote");
    if (state.remote) {
      remote.textContent = state.remote.versionName + "（" + state.remote.versionCode + "）";
    } else {
      remote.textContent = "尚未检查";
    }
    C.$("update-auto").textContent = autoEnabled() ? "开" : "关";
    C.$("update-auto").classList.toggle("active", autoEnabled());
    C.$("update-notes").textContent = (state.remote && state.remote.notes) || "";
    C.$("update-status").textContent = state.status || "";
    C.$("update-check").disabled = state.busy;
    const install = C.$("update-install");
    install.disabled = state.busy || !state.remote || !!canInstall(state.remote);
  }

  async function check(silent) {
    if (state.busy) return state.remote;
    state.busy = true;
    state.status = "正在检查更新…";
    paint();
    try {
      await localVersion();
      const remote = await fetchRemote();
      state.remote = remote;
      if (!isNewer(remote)) {
        state.status = "已是最新版本";
      } else {
        const reason = canInstall(remote);
        state.status = reason || ("发现新版本 " + remote.versionName);
      }
      return remote;
    } catch (exc) {
      state.status = exc.message || "无法检查更新";
      if (!silent) C.showNotice(state.status);
      return null;
    } finally {
      state.busy = false;
      paint();
    }
  }

  function nativeInstall(url, sha256, size) {
    return new Promise(function (resolve) {
      const id = String(++seq);
      pending[id] = resolve;
      root.MomNative.installUpdate(id, url, sha256, String(size));
    });
  }

  async function install() {
    if (state.busy) return;
    const remote = state.remote || await check(false);
    if (!remote) return;
    const reason = canInstall(remote);
    if (reason) {
      state.status = reason;
      paint();
      C.showNotice(reason);
      return;
    }
    if (!nativeReady()) {
      state.status = "请在手机应用里下载并安装";
      paint();
      C.showNotice(state.status);
      return;
    }
    const ok = await C.confirmDialog(
      "下载并安装",
      "将安装 " + remote.versionName + "。安装时系统会再确认一次。"
        + (remote.notes ? "\n\n" + remote.notes : "")
    );
    if (!ok) return;
    state.busy = true;
    state.status = "正在下载安装包…";
    paint();
    try {
      const result = await nativeInstall(apkUrl(remote.url), remote.sha256, remote.size);
      if (result.phase === "error") {
        state.status = result.detail || "更新失败";
        C.showNotice(state.status);
      } else {
        state.status = result.detail || "请在系统安装确认中点安装";
      }
    } catch (exc) {
      state.status = exc.message || "更新失败";
      C.showNotice(state.status);
    } finally {
      state.busy = false;
      paint();
    }
  }

  async function startupCheck() {
    if (!autoEnabled()) return;
    const remote = await check(true);
    if (!remote || !isNewer(remote)) return;
    const reason = canInstall(remote);
    if (reason && reason !== "已是最新版本") {
      C.showNotice(reason);
      return;
    }
    const ok = await C.confirmDialog(
      "发现新版本",
      "当前 " + state.local.versionName + "，服务器 " + remote.versionName + "。现在下载并安装？"
        + (remote.notes ? "\n\n" + remote.notes : "")
    );
    if (ok) {
      if (root.MomApp && root.MomApp.chooseView) root.MomApp.chooseView("settings");
      await install();
    }
  }

  function bind() {
    const checkBtn = C.$("update-check");
    if (!checkBtn) return;
    checkBtn.onclick = function () { check(false); };
    C.$("update-install").onclick = function () { install(); };
    C.$("update-auto").onclick = function () {
      setAuto(!autoEnabled());
      paint();
    };
    localVersion().then(paint);
  }

  root.MomUpdate = {
    bind: bind,
    paint: paint,
    check: check,
    install: install,
    startupCheck: startupCheck,
    localVersion: localVersion,
  };
})(window);
