# 新品牌图标接线交付

2026-12-06，直接采用用户原图：
`/Users/xylo/Desktop/d1c31ff7333312a9f5847fb20dbdb4d1.png`。

原图及以下两份复制资源的 SHA-256 均为：
`9fd23f68cbff15e39994acdf1a777b605dbb62531fc1766242a02ca522912dd5`。

- Web 原件：`frontend/assets/brand/new-logo-original.png`。`frontend/index.html` 品牌标与 `frontend/src/main.js` 的 `icon("train-logo")` 使用 PNG；动态品牌标关闭功能图标的颜色滤镜。LM Web 覆盖页面 `android/lm-webapp/index.html` 同步引用共享资源。
- Android 原件：`android/app/src/main/res/drawable-nodpi/brand_logo.png`。`RailIcon.kt` 的 `train-logo` 分支直接用 Compose `Image` 与 PNG `painterResource`，无 tint；所有调用该品牌分支的聊天、历史等入口同步替换。
- Android 启动图标：传统 mipmap/drawable 图标以 bitmap 容器引用原件；自适应前景用 12dp inset 留出系统图标裁切空间。Compose 不加载这些 XML bitmap 容器。

完整保留原图像素、白边与阴影，未重新绘制、压缩或改变页面布局。后续如需减小图片外白边，可在品牌展示容器中统一裁切，并按现有设计边界验证；原件应继续保留。启动器遮罩在不同设备上的实际观感需设备检查。

验证：`:app:processDebugResources` 和 `:app:compileDebugKotlin` 离线构建成功；Web JavaScript 语法检查与 `git diff --check` 通过。未构建整 APK，未进行设备或浏览器视觉验收。

旧 `train-logo.svg` 保留供历史视觉测试导航及基线使用，产品运行入口已改为新 PNG。历史截图不能作为新图标的视觉验收证据；未修改历史测试导航或截图。
