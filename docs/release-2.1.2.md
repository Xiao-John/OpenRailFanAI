<!-- release-config
{
  "repository": "Xiao-John/OpenRailFanAI",
  "target_branch": "main",
  "version": "2.1.2",
  "previous_version": "2.1.1",
  "title": "OpenRailFanAI 2.1.2 · 离线路由换线修复",
  "include_dictionary": true,
  "validation": "当前 main 可复现四站换线用例；补丁通过路由和独立数据包测试。同一公开数据包的四组车站对的冒烟查询结果不变。未完成 Android 签名与真机验收。"
}
-->

## 修复

- 修复离线路由在同一节点收到不同线路的到达路径时，可能丢掉后续换线成本更低路线的问题。
- 选路仍按既有的线路惩罚规则评分，显示里程口径不变。离线数据包格式与独立更新方式不变。
