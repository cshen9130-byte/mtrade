# 华为手机兼容说明

事件视界的 APK 在这两台华为折叠屏上，至少都要能正常打开、滚动和切换页面。以后加功能，也按这两台验收。

| 角色 | 型号 | 型号代码 | 系统 | 软件版本 |
| --- | --- | --- | --- | --- |
| 本机 | HUAWEI Mate X5 | ALT-AL10 | HarmonyOS 7.0.0 | 7.0.0.111 SP13 |
| 同事手机 | HUAWEI Mate X7 典藏版 | DEL-AL20 | HarmonyOS 7.0.0 | 7.0.0.130 SP6 |

两台都通过 **卓易通** 运行 APK。HarmonyOS 7 不能直接装这个 Android 包，所以兼容问题要按卓易通容器来看，不能只按普通安卓手机来看。

同事确认可用的版本是 **2.3.14**。

## 当时的问题

1. 同事的 Mate X7 打开应用后，顶部系统栏一直闪。
2. 在侧栏切换栏目，或滑动、点选内容时，页面会卡住。
3. 本机 Mate X5 起初没有顶部闪烁。后来 2.3.12 在本机一打开就退出。

两台都走卓易通，但系统补丁和容器实现不同。Mate X5 停在 7.0.0.111，Mate X7 已到 7.0.0.130。同一套窗口调用，在 X5 上可能被吞掉，在 X7 上会反复重绘状态栏；更新的窗口接口在 X5 的容器里还可能直接让进程退出。

## 原因

### 顶部闪烁

应用如果反复调用这些接口，卓易通会重画状态栏：

- `setStatusBarColor`
- `setSystemUiVisibility`
- `theme-color`
- 沉浸式 / 透明状态栏 / `LAYOUT_FULLSCREEN`
- `setDecorFitsSystemWindows`
- `WindowInsetsController`

账本每 100 毫秒刷新一次。页面重绘本身不一定改状态栏，但只要窗口属性被再次写入，Mate X7 的顶部就会闪。本机 111 这套容器当时没有把这种重绘表现出来。

### 打开即退出

2.3.12 在启动时调用了 `WindowInsetsController`，并继续走沉浸式窗口。Mate X5 的卓易通会把 `SDK_INT` 报成较新版本，但部分 API 30 窗口方法并不存在。结果是 `NoSuchMethodError`，应用在 `onCreate` 阶段退出。

`catch (Exception)` 接不住这种错误，必须接 `Throwable`。更稳妥的做法是启动路径根本不要调用这些新窗口接口。

### 滑动卡住

卡住来自多层竖向滚动叠在一起：

- 页面自己滚
- 表格 `max-height` 后再滚
- 展开态主界面里账户表、持仓表再各滚一层
- `100vh` / `100dvh` 和卓易通 WebView 实际高度不一致
- 实时刷新整表重绘时把滚动位置清掉

手指落在表格上时，外层页面接不到滑动，看起来就像卡死。

## 2.3.14 怎么修的

### 启动和状态栏

`MainActivity` 回到普通窗口，不再做沉浸式：

- 主题里把状态栏固定成红色 `#FFB42318`，和顶栏同色。
- `setContentView(webView)`，页面从状态栏下方开始画。
- 状态栏颜色和 `setSystemUiVisibility` 只在启动时设一次。
- `onResume`、账本刷新、页面重绘都不再改状态栏。
- 切换深色主题时只改导航栏颜色，不再动状态栏。
- 启动阶段的窗口调用、广播注册、通知权限、雷达前台服务都包在 `Throwable` 里。某个卓易通接口缺失时，应用继续打开。

相关文件：

- `mobile/android/src/com/momlive/quant/MainActivity.java`
- `mobile/android/src/com/momlive/quant/RadarService.java`
- `mobile/android/res/values/styles.xml`
- `mobile/android/res/values-v27/styles.xml`

### 滚动

页面只保留一个竖向滚动容器：

- 合上：整页滚动。表格可以左右滑，但不再单独竖滑。
- 展开：左侧菜单固定，右侧 `#workspace` 滚动。
- 主界面表格取消 `30vh` / `28vh` 限高，避免表内再套一层竖滑。
- 展开态高度用 `100%`，不用 `100dvh`。
- 表格重绘后恢复原来的 `scrollTop` / `scrollLeft`。
- 手指按住或刚滑过时，先不重绘表格。

相关文件：

- `mobile/android/assets/app.css`
- `mobile/android/assets/core.js`
- `mobile/android/assets/pages.js`
- `mobile/android/assets/app.js`

展开判断仍是：`innerWidth >= 600 && innerHeight >= 560`。Mate X7 外屏大约 393 宽，内屏大约 804 宽，这个判断能分开合上和展开。

## 以后加功能时必须遵守

1. 新功能至少在 Mate X5 `ALT-AL10` / 7.0.0.111 和 Mate X7 典藏版 `DEL-AL20` / 7.0.0.130 上各看一遍。两台都用卓易通打开。
2. 启动路径只用这两台已经跑通过的旧窗口接口。不要在 `onCreate`、`onResume` 里调用 `WindowInsetsController`、`setDecorFitsSystemWindows`、透明状态栏或 `LAYOUT_FULLSCREEN`。
3. 状态栏颜色保持红色，启动后不要再改。不要加 `theme-color`，不要在定时刷新里改系统栏。
4. 新的 Android 接口先判断版本，再包住 `Throwable`。卓易通报出的 `SDK_INT` 不等于方法真的存在。
5. 合上时只让页面竖滑，展开时只让右侧内容区竖滑。新表格、新列表不要再加一层竖向 `overflow: auto` 加固定高度。
6. 高度用 `100%` 或实际 WebView 高度。不要把 `100vh` / `100dvh` 当作唯一高度。
7. 实时刷新只改有变化的文字和单元格。不要整页重建，不要在滑动过程中重绘。
8. 折叠、展开、分屏后，侧栏切换和上下滑动都要还能用。Mate X7 外屏按手机布局，内屏按展开布局。
9. 改完先升 `mobile/version.json`，再打包。发布前确认两台都能打开，顶部不闪，滑动不卡。

## 验收

每台手机都做这些：

1. 冷启动，登录页或已登录主界面要停住，不能闪退。
2. 看顶部时间、信号、电量，停留和切换页面时都不能闪。
3. 合上时上下滑动主界面、持仓和设置。
4. 展开时用左侧菜单切换栏目，再滑动右侧内容。
5. 登录后等账本刷新，滑动过程中页面不能被刷新打断。
6. 如需覆盖安装，用卓易通打开 `https://8.154.33.143/app/mobile/mom-quant.apk`。应用能打开时，也可以走 **设置 → 更新**。
