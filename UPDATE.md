# 发布新版本

每次打出新的安装包，最后都要发到更新服务器。只留在本机时，程序里的 **设置 → 更新** 看不到这一版。

更新服务器是 [https://8.154.33.143](https://8.154.33.143)。

- 版本清单：`https://8.154.33.143/app/desk/version.json`
- 安装包：`https://8.154.33.143/app/desk/mom-live-setup.exe`

程序只从这两个地址更新，并且会核对 sha256。

## 每次构建都按这个顺序做完

1. 打开本目录的 `version.json`，把 `versionCode` 加 1，并改 `versionName`。安装包里必须带上这个文件，程序靠它知道自己的版本。
2. 打出安装包。安装包文件名可以自定，发布时会上传成 `mom-live-setup.exe`。
3. 运行下面的命令。这一步把安装包和版本清单发到服务器：

```powershell
powershell -ExecutionPolicy Bypass -File publish_update.ps1 -Installer "安装包的完整路径" -Notes "这一版改了什么"
```

`publish_update.ps1` 会：

- 拒绝上传：如果 `versionCode` 没有比服务器上的更高，说明安装包还是旧版本，需要先改 `version.json` 再重新打包。
- 计算安装包的 sha256 和大小，写进版本清单。
- 上传到 `8.154.33.143` 的 `/var/www/market_dashboard_website/app/desk/`，也就是网站上 `/app/desk/` 的目录。
- 把同一份版本清单写到 `D:\coding\market_website\public\app\desk\version.json`。

第 3 步完成后，把 `market_website` 里的 `public/app/desk/version.json` 提交并推送。以后网站重新部署时，版本清单才不会被旧文件盖掉。安装包不要放进 git。

安装包还没准备好时，不要运行 `publish_update.ps1`。

## 用户侧

**设置 → 更新** 里可以勾选 **自动更新**，或点 **检查更新**。自动更新只在启动时检查，发现新版本后询问是否安装，不会在使用中直接覆盖。
