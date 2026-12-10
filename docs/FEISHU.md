# 飞书企业接入

飞书企业可以使用飞书网页登录 AI 平台，并在「组织架构 → 飞书」导入应用可见范围内的通讯录成员。钉钉和账号口令入口按原配置提供。

## 配置飞书自建应用

1. 在飞书开放平台创建企业自建应用，记录 **App ID、App Secret 和企业 Tenant Key**。配置应用可用范围并发布版本，由企业管理员审批。
2. 在应用的安全设置中登记回调地址。使用用户实际打开 AI 平台的同一个域名和协议，例如 `https://ai.example.com/v1/auth/feishu/callback`。飞书凭据由运维注入服务环境。
3. 为网页登录开启用户基础信息读取权限 `contact:user.base:readonly`。如果要同步通讯录，再开启应用身份读取通讯录权限，并在开放平台限制企业、部门和人员的可见范围。

[飞书网页登录说明](https://open.feishu.cn/document/qr-code-scanning-login-for-web-app/introduction) · [飞书 OAuth 参数与 PKCE](https://open.feishu.cn/document/uAjLw4CM/uYjL24iN/mobile-app) · [通讯录权限说明](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/contact-v3/department)

## 配置 AI 平台

```dotenv
EAP_FEISHU__ENABLED=true
EAP_FEISHU__APP_ID=cli_replace_me
EAP_FEISHU__APP_SECRET=replace_me
EAP_FEISHU__TENANT_KEY=replace_me
EAP_FEISHU__REDIRECT_URI=https://ai.example.com/v1/auth/feishu/callback
EAP_FEISHU__DIRECTORY_ENABLED=true
EAP_FEISHU__ROOT_DEPARTMENT_ID=0
EAP_FEISHU__AUTO_CREATE_USERS=false
```

- `ROOT_DEPARTMENT_ID` 默认是 `0`。如果应用只被授权访问某个子树，填写该部门的 `open_department_id`。
- `AUTO_CREATE_USERS` 默认关闭。管理员可先导入通讯录，再让员工登录。开启后，在飞书应用可用范围内完成授权的用户可首次建号。
- 可选的 `EAP_FEISHU__DEFAULT_ROLE` 只为新账号授予已有平台角色，可设为企业批准的最小权限角色。留空时新账号没有自动授予的角色。

执行 `alembic upgrade head`，然后重启认证服务和平台网关。使用工作区源码部署时，更新前端构建产物。平台仍需具备签发自身登录令牌的配置。

## 联调与验收

1. 管理员进入 **组织架构 → 飞书 → 立即同步**。查看导入人数、部门和平台账号状态。
2. 退出平台后点击 **飞书登录**。授权成功后，使用本地账号的 RBAC 和数据范围进入工作台。
3. 重复同步同一批成员，确认平台用户数不增加。停用测试成员后再同步，确认账号仍为停用状态。
4. 验证其他飞书租户的账号被拒绝，并检查钉钉与账号口令登录仍可工作。

账号按飞书应用、企业租户和用户 `open_id` 绑定。已有钉钉或本地账号保留原有权限和身份，飞书账号通过企业身份绑定独立识别。通讯录同步以新增和更新为主，平台停用状态由管理员维护。当前页面显示成员及部门路径，部门自动授角色、飞书事件推送与离职联动可在后续迭代接入。
