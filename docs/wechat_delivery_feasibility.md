# WeChat / WeCom Delivery Feasibility

## Verified local implementation

The repository contains `delivery.providers.WeComWebhookDeliveryProvider`.
It uses the official Enterprise WeChat custom-bot webhook message shape:

```json
{
  "msgtype": "text",
  "text": {"content": "..."}
}
```

The adapter is provider-neutral at the application boundary, does not log the
webhook URL or digest body, bounds text to the documented 2048-byte text limit,
and converts provider/network failures into sanitized `DeliveryError` values.

## External prerequisite

No webhook or Enterprise WeChat organization credentials are configured in the
current environment, so no live WeCom request was made.

To use this path, the user must:

1. belong to an Enterprise WeChat organization/group;
2. have permission to add a custom message-push bot to the target group;
3. create the bot in the group management UI and copy its webhook URL;
4. pass the URL through a local secret mechanism.

Tencent's official guide documents the UI flow and states that the webhook is
shown after bot creation and visible only to its creator:

- [Tencent Cloud: 企业微信群机器人获取 Webhook](https://intl.cloud.tencent.com/zh/document/product/1254/78645?lang=zh)

The corresponding Enterprise WeChat developer references are:

- [群机器人配置说明](https://developer.work.weixin.qq.com/document/path/91770)
- [发送应用消息](https://developer.work.weixin.qq.com/document/path/90238)

The application-message route is intentionally not implemented here because it
requires a different setup: an Enterprise WeChat organization, a self-built
application, application ID/corp credentials, access-token handling, and a
recipient within the app's visibility scope. A group webhook is the smallest
legitimate local delivery path.

## Manual command after setup

From the repository root:

```powershell
Set-Location backend/app
python -m run_mvp --connector sample --delivery wecom --wecom-webhook $env:WECOM_WEBHOOK_URL --db-path ..\data\inbox_mvp.sqlite3
```

The webhook URL must not be committed to `.env`, `.env.example`, source files,
SQLite rows, or logs.

