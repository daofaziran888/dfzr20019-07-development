# 桥梁结构监测数据总线服务

接收各桥址传感器上报的位移、应变与振动数据，按桥梁分段和采集周期归集，将分析批次结果推送至第三方评估平台。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 桩号切段

已确认桥段按分界桩号拆成两段并启用，旧段归档，起讫桩号原样保留供复查。

```sh
# 1. 申请切段（申请编号幂等；生成两个待启用新段编号并返回切换回执）
curl -X POST http://127.0.0.1:8000/api/bridge_seg/4/split -H 'Content-Type: application/json' \
  -d '{"申请编号":"SPLIT-001","分界桩号":"K12+350","左段号":"B1-A","右段号":"B1-B"}'

# 2. 养护员确认新界线：旧段归档、新段生效，并输出在途传感器登记办理结果
curl -X POST http://127.0.0.1:8000/api/bridge_seg/4/split/confirm -H 'Content-Type: application/json' \
  -d '{"申请编号":"SPLIT-001","生效时刻":"2026-12-05 10:00:00","办理人":"养护员-王"}'

# 3. 生效后的设备登记凭切换回执与实际桩号关联新桥段
curl -X POST http://127.0.0.1:8000/api/intake/sensor -H 'Content-Type: application/json' \
  -d '{"传感器编号":"S-361","安装桥段":"B1","测量类型":"位移","安装桩号":"K12+360","切换回执":"SWITCH-0001"}'
```

- 同一申请编号重发返回原切换回执；新段编号在申请阶段生成，重复确认不会再生成编号。
- 分界桩号按 `[起点, 终点)` 归属，`K12+350` 只落在右侧新段，不会同时属于两段。
- 已确认设备在生效时刻自动归入实际桩号所在的新段；生效前的采集仍按旧段识别，读数记录 `采集时桥段` 与 `识别依据`。
- 在途传感器登记若无法判定归属，办理结果给出“需改填”的桩号依据；生效后的读数会明确回报，而不是静默记到旧段。
- 切段确认与设备登记使用同一写事务快照；`GET /api/bridge_seg/{id}/split` 可按桥段 id 或申请编号查询回执，`GET /api/bridge_split` 列出全部切段记录。

