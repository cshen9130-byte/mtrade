/* Full phone desk. Live book always comes from the trading server. */
(function () {
  const C = window.MomCore;
  const B = window.MomBook;
  const R = window.MomRisk;
  const P = window.MomPages;
  const Q = window.MomQuant;

  const VIEWS = [
    { id: "main", title: "主界面", group: "母层观测", bottom: true },
    { id: "option", title: "期权盈亏", group: "母层观测", bottom: true },
    { id: "parent_exposure", title: "期权敞口", group: "母层观测" },
    { id: "var", title: "组合VaR", group: "母层观测", bottom: true },
    { id: "mcr", title: "风贡时序", group: "母层观测" },
    { id: "radar", title: "边际雷达", group: "母层观测" },
    { id: "sector", title: "板块持仓", group: "母层观测" },
    { id: "product", title: "品种持仓", group: "母层观测" },
    { id: "nav", title: "净值曲线", group: "子层观测" },
    { id: "exposure", title: "期权敞口", group: "子层观测" },
    { id: "quant", title: "量化交易", group: "交易", bottom: true },
    { id: "settings", title: "设置", group: "设置", bottom: true },
  ];

  const $ = C.$;

  function viewMeta(id) {
    return VIEWS.find(function (item) { return item.id === id; }) || VIEWS[0];
  }

  function showLogin(message) {
    B.stop();
    Q.stop();
    if (window.MomRadar) MomRadar.haltWatch();
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
    $("login-error").textContent = message || "";
    $("login-btn").disabled = false;
    $("login-btn").textContent = "登录";
  }

  async function bootDesk() {
    $("login").classList.add("hidden");
    $("app").classList.remove("hidden");
    $("who").textContent = C.state.user;
    $("login-pass").value = "";
    C.applyFold();
    C.applyTheme(C.storeLoad("theme") || "light");
    const group = C.storeLoad("group");
    C.state.group = group === "rc" || group === "rx" ? group : "all";
    paintGroup();
    paintNav();
    try { await R.fetchModel(); } catch (exc) { C.showNotice(exc.message || "组合VaR模型没有取到"); }
    B.start();
    if (window.MomRadar) MomRadar.start();
    chooseView(C.storeLoad("view") || "main");
    if (window.MomUpdate) MomUpdate.startupCheck();
  }

  function paintGroup() {
    document.querySelectorAll("#group-pick button").forEach(function (button) {
      button.classList.toggle("active", button.getAttribute("data-group") === C.state.group);
    });
  }

  function paintNav() {
    const drawer = $("drawer-list");
    if (!drawer.childElementCount) {
      let last = "";
      VIEWS.forEach(function (item) {
        if (item.group !== last) {
          const head = document.createElement("div");
          head.className = "nav-group";
          head.textContent = item.group;
          drawer.appendChild(head);
          last = item.group;
        }
        const button = document.createElement("button");
        button.textContent = item.title;
        button.setAttribute("data-view", item.id);
        button.onclick = function () { chooseView(item.id); closeDrawer(); };
        drawer.appendChild(button);
      });
    }
    drawer.querySelectorAll("button[data-view]").forEach(function (button) {
      button.classList.toggle("active", button.getAttribute("data-view") === C.state.view);
    });
    const bottom = $("bottom-nav");
    if (!bottom.childElementCount) {
      VIEWS.filter(function (item) { return item.bottom; }).forEach(function (item) {
        const button = document.createElement("button");
        button.textContent = item.title;
        button.setAttribute("data-view", item.id);
        button.onclick = function () { chooseView(item.id); };
        bottom.appendChild(button);
      });
    }
    bottom.querySelectorAll("button[data-view]").forEach(function (button) {
      button.classList.toggle("active", button.getAttribute("data-view") === C.state.view);
    });
  }

  function closeDrawer() {
    $("drawer").classList.remove("open");
    $("drawer-mask").classList.add("hidden");
  }

  function openDrawer() {
    $("drawer").classList.add("open");
    $("drawer-mask").classList.remove("hidden");
  }

  function setFocus(on) {
    document.body.classList.toggle("focus", !!on);
    $("focus-btn").textContent = on ? "还原" : "全屏";
    closeDrawer();
    if (!$("app").classList.contains("hidden")) {
      if (C.state.view === "quant") Q.render();
      else if (C.state.view === "radar" && window.MomRadar) MomRadar.render();
      else if (C.state.view !== "settings") P.render(C.state.view, true);
    }
  }

  function setAccountsOnly(on) {
    document.body.classList.toggle("accounts-only", !!on);
    $("accounts-only-btn").textContent = on ? "显示全部" : "只看主表";
    closeDrawer();
    if (!$("app").classList.contains("hidden") && C.state.view === "main") P.render("main", true);
  }

  function chooseView(id) {
    const meta = viewMeta(id);
    C.state.view = meta.id;
    C.storeSave("view", meta.id);
    $("view-title").textContent = meta.title;
    if (meta.id !== "main" && document.body.classList.contains("accounts-only")) setAccountsOnly(false);
    document.querySelectorAll(".view").forEach(function (node) {
      node.classList.toggle("hidden", node.getAttribute("data-view") !== meta.id);
    });
    paintNav();
    if (meta.id !== "mcr" && P.exitChartFull) P.exitChartFull();
    if (meta.id === "quant") Q.start();
    else Q.stop();
    if (meta.id === "settings") {
      paintSettings();
      if (window.MomUpdate) MomUpdate.paint();
    }
    else if (meta.id === "radar" && window.MomRadar) {
      MomRadar.render();
      MomRadar.pull();
    }
    else P.render(meta.id, true);
    closeDrawer();
  }

  function paintLink() {
    const link = $("link");
    let text = B.state.error || "正在读取服务器融航";
    if (B.state.ok) {
      const age = Math.max(0, Date.now() / 1000 - (B.state.asOf || 0));
      text = "服务器融航 " + (age < 3 ? "已连接" : age.toFixed(0) + " 秒前");
    }
    if (link.textContent !== text) link.textContent = text;
  }

  function paintSettings() {
    $("settings-user").textContent = C.state.user || "";
    $("settings-source").textContent = "服务器";
    $("settings-host").textContent = C.BOOK_API;
    $("theme-light").classList.toggle("active", C.state.theme !== "dark");
    $("theme-dark").classList.toggle("active", C.state.theme === "dark");
    $("settings-book").textContent = B.state.ok
      ? ("账户 " + B.state.accounts.length + "    持仓 " + B.state.positions.length)
      : (B.state.error || "还没有服务器融航");
  }

  let paintedAsOf = 0;
  let paintedOk = false;
  let paintedError = "";
  let paintPending = false;
  let lastUiPaint = 0;

  function onBook() {
    paintLink();
    if (window.MomRadar) {
      if (B.state.closed) MomRadar.haltWatch();
      else if (C.state.token && !document.hidden) MomRadar.start();
    }
    const same = B.state.ok === paintedOk && B.state.asOf === paintedAsOf && B.state.error === paintedError;
    paintedAsOf = B.state.asOf;
    paintedOk = B.state.ok;
    paintedError = B.state.error || "";
    if (same && !paintPending) return;
    if (!same) P.noteBook();
    if ((C.pageHeld && C.pageHeld()) || Date.now() - lastUiPaint < 400) {
      paintPending = true;
      schedulePaintFlush();
      return;
    }
    paintPending = false;
    lastUiPaint = Date.now();
    if (C.state.view === "settings") paintSettings();
    else if (C.state.view === "radar" && window.MomRadar) MomRadar.render();
    else if (C.state.view !== "quant") P.render(C.state.view);
  }

  let lastWidth = window.innerWidth;
  let lastHeight = window.innerHeight;
  let lastFold = null;
  let resizeWait = 0;
  let paintFlushTimer = 0;

  function schedulePaintFlush() {
    if (paintFlushTimer) return;
    paintFlushTimer = setTimeout(function () {
      paintFlushTimer = 0;
      if (paintPending) onBook();
    }, 850);
  }

  function onResize(force) {
    const forced = force === true;
    clearTimeout(resizeWait);
    resizeWait = setTimeout(function () {
      const width = window.innerWidth;
      const height = window.innerHeight;
      const fold = C.foldOpen();
      const widthJump = Math.abs(width - lastWidth) >= 24;
      const heightJump = Math.abs(height - lastHeight) >= 24;
      lastWidth = width;
      lastHeight = height;
      if (!forced && !widthJump && !heightJump && lastFold === fold) return;
      lastFold = fold;
      C.applyFold();
      if (!$("app").classList.contains("hidden")) {
        if (C.state.view === "quant") Q.render();
        else if (C.state.view === "radar" && window.MomRadar) MomRadar.render();
        else if (C.state.view !== "settings") P.render(C.state.view, true);
      }
    }, forced ? 80 : 160);
  }

  window.__onNativeResize = onResize;
  window.__onAndroidBack = function () {
    if (!$("dialog").classList.contains("hidden")) {
      $("dialog-cancel").click();
      return true;
    }
    if (P.exitChartFull && P.exitChartFull()) return true;
    if (document.body.classList.contains("accounts-only")) {
      setAccountsOnly(false);
      return true;
    }
    if (document.body.classList.contains("focus")) {
      setFocus(false);
      return true;
    }
    if ($("drawer").classList.contains("open")) {
      closeDrawer();
      return true;
    }
    if (C.state.view !== "main" && !$("app").classList.contains("hidden")) {
      chooseView("main");
      return true;
    }
    return false;
  };

  function bind() {
    $("login-name").value = C.storeLoad("identifier");
    $("login-btn").onclick = async function () {
      const identifier = $("login-name").value.trim();
      const password = $("login-pass").value;
      if (!identifier || !password) {
        $("login-error").textContent = "请输入账户名和密码";
        return;
      }
      $("login-btn").disabled = true;
      $("login-btn").textContent = "正在验证…";
      $("login-error").textContent = "";
      C.storeSave("identifier", identifier);
      const result = await C.login(identifier, password);
      if (!result.ok) {
        $("login-error").textContent = result.error;
        $("login-btn").disabled = false;
        $("login-btn").textContent = "登录";
        $("login-pass").value = "";
        return;
      }
      C.state.token = result.token;
      C.state.user = result.name;
      C.storeSave("token", result.token);
      C.storeSave("user", result.name);
      bootDesk();
    };
    $("login-pass").addEventListener("keydown", function (event) {
      if (event.key === "Enter") $("login-btn").click();
    });
    $("logout").onclick = function () {
      C.state.token = "";
      C.storeSave("token", "");
      showLogin("");
    };
    $("menu-btn").onclick = openDrawer;
    $("drawer-mask").onclick = closeDrawer;
    $("focus-btn").onclick = function () { setFocus(!document.body.classList.contains("focus")); };
    $("accounts-only-btn").onclick = function () {
      setAccountsOnly(!document.body.classList.contains("accounts-only"));
    };
    document.querySelectorAll("#group-pick button").forEach(function (button) {
      button.onclick = function () {
        C.state.group = button.getAttribute("data-group");
        C.storeSave("group", C.state.group);
        paintGroup();
        if (C.state.view === "radar" && window.MomRadar) MomRadar.pull();
        else if (C.state.view !== "quant" && C.state.view !== "settings") P.render(C.state.view, true);
      };
    });
    $("theme-light").onclick = function () { C.applyTheme("light"); paintSettings(); };
    $("theme-dark").onclick = function () { C.applyTheme("dark"); paintSettings(); };
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        B.stop();
        Q.stop();
        if (window.MomRadar) MomRadar.stop();
        return;
      }
      if (!C.state.token) return;
      B.start();
      if (window.MomRadar && !B.state.closed) MomRadar.start();
      if (C.state.view === "quant") Q.start();
    });
    window.__openRadar = function () {
      if (C.state.token) chooseView("radar");
    };
    P.bind();
    if (window.MomRadar) MomRadar.bind();
    Q.bind();
    if (window.MomUpdate) MomUpdate.bind();
    B.onChange(onBook);
  }

  function boot() {
    C.applyFold();
    lastFold = C.foldOpen();
    lastWidth = window.innerWidth;
    lastHeight = window.innerHeight;
    C.applyTheme(C.storeLoad("theme") || "light");
    if (C.lockSafeArea) C.lockSafeArea();
    if (C.bindPageHold) C.bindPageHold();
    bind();
    const token = C.storeLoad("token");
    const user = C.storeLoad("user");
    if (token) {
      C.state.token = token;
      C.state.user = user;
      bootDesk();
    } else {
      showLogin("");
    }
  }

  window.MomApp = { showLogin: showLogin, chooseView: chooseView };
  boot();
})();
