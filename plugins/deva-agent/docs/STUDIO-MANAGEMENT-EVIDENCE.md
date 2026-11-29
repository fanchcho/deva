# Studio 信任、升级与回滚

信任确认属于宿主安装/升级表单。复选框重新打开后未勾选不等于已安装插件失去运行权限；需检查 enabled、运行账号及加载错误。插件不能自签 trusted、自动勾选确认或直接改宿主登记文件。

安装、升级和回滚通过插件中心或官方管理 API 操作。升级需填写服务端实际可读的成品目录；回滚依赖宿主保留的 previous 版本。没有旧副本时重新安装可信旧包。回滚不恢复用户 config 或凭据。

## 排查版本未切换

- 到「版本与运行」查看当前版本、上一版本及实际加载目录。安装来源目录不一定是当前加载目录。
- 内容不同但版本相同的包，不能只靠版本名判断。比对实际加载目录内 package.json、client.mjs 和 server.mjs；当前版本加载日志包含 `loaded version=... clientSha256=...`。旧包可能没有该日志。
- 若仍显示新代码，检查开发目录绑定与加载日志；不要手工改版本号、覆盖宿主安装目录或编辑 state.json。
- 升级后重新打开插件设置页；重载只重新加载已安装版本，不获取新包。

在 macOS 上可用已有 Node 和 shasum 检查实际加载目录：

```sh
deva_check_package() {
  node -e '
    const fs = require("node:fs");
    const path = require("node:path");
    const dir = fs.realpathSync(process.argv[1]);
    const pkg = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8"));
    const manifest = JSON.parse(fs.readFileSync(path.join(dir, "plugin.json"), "utf8"));
    console.log("directory=" + dir);
    console.log("id=" + manifest.id);
    console.log("version=" + pkg.version);
  ' "$1" || return
  shasum -a 256 "$1/client.mjs" "$1/server.mjs"
}

# 将下面的示例路径替换为宿主实际加载的安装目录，再执行。
deva_check_package '/实际加载的安装目录'
```
