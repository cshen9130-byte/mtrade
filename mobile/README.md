# 量化交易手机版

这是桌面端 **交易 → 量化交易** 的手机控制端。只包含 rx000、rx222、rc20。观测页、融航内存读取都不在这个安装包里。

下单仍由交易服务器完成。手机会先登录母基金AI投研系统，再通过 `https://8.154.33.143/api/desk/quant` 查看和操作策略。关掉手机应用不会撤销服务器已经接受的指令。

## 安装到华为手机

1. 把 `mobile/dist/mom-quant.apk` 拷到手机。
2. 打开文件，允许安装未知来源应用。
3. 用有交易权限的投研系统账户登录。

华为手机不需要 Google Play。应用需要能访问互联网。

## 重新打包

```powershell
powershell -ExecutionPolicy Bypass -File mobile\build_apk.ps1
```
