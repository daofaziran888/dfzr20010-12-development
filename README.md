# 体育赛事编排调度服务

赛程主管、裁判组和代表队通过调度服务管理比赛项目、场次编排、成绩录入和排名计算，确保每个赛项的赛程不冲突、成绩可溯源。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 机位交接

转播机位按场次开单核定，交接单只赋予所列平台在指定场次的机位资格；同一机位同一时段
只能有一家平台取得实际进场权限。模块 key 为 `camera_handover`，通用增查接口为
`/api/camera_handover`，动作通过 `POST /api/camera_handover/{id}/actions` 执行：

| 动作 | 办理方 | 说明 |
| --- | --- | --- |
| `登记并场` | 调度员 | 在原单备注（`remark`）写明接任平台，原记录载明交割权限与归属 |
| `核定交接` | 场次编排 | 核对交接单后核定接任平台，原台转入待出场 |
| `验件登记` | 门岗 | 记录设备已通过门岗验件 |
| `入位确认` | 门岗 | 放行已验件设备、要求验件，或提示须等原台出场 |
| `旧台出场` | 门岗 | 核对原平台和机位后登记出场，释放机位 |
| `撤回记录` | 调度员 | 撤回尚未入位的申请 |

门岗与场次编排的核对接入：

```sh
# 过门确认：本次可否放行，以及另一次申请需验件、接续还是等出场
curl "http://127.0.0.1:8000/api/camera_handover/gate-check?slot_id=1&camera=CAM-3"

# 单张交接单结论
curl http://127.0.0.1:8000/api/camera_handover/entries/2/conclusion

# 出场核对：按原平台和机位定位已登记入场的设备
curl "http://127.0.0.1:8000/api/camera_handover/lookup?camera=CAM-3&platform=平台A"

# 并场接任记录：原记录权限、归属与交接链路
curl http://127.0.0.1:8000/api/camera_handover/slots/1/handover
```

示例数据中平台 A 已在场次 1 的 `CAM-3` 机位入位（`CAM-A-01`），第二台设备 `CAM-A-02`
已完成验件仍在门外，可直接按上面的接口核对放行条件。
