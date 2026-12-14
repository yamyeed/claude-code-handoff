# demo-project

<!-- project: /Users/you/code/demo-project -->

## 当前状态

- 下一步：把登录页的校验逻辑抽成共享模块，补 3 条单测
- 卡在：单测里 mock 的 token 过期路径还没搞定
- 关键文件：
  - `src/auth/login.ts`（校验逻辑）
  - `src/auth/__tests__/login.test.ts`

## 时间线

- 12-14 18:40 完成登录页校验重构初稿；3 条单测已写，1 条失败（mock 过期）
- 12-14 17:15 读完 `src/auth/` 下 4 个文件，确认 token 解析可复用
- 12-14 16:00 建立 handoff，开始登录模块
