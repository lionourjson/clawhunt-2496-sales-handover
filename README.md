# 【S3-SALES-058】会员空间平台 · 会员经理领取交接、退回补充与同步会员 CRM 接口

实现签约交接 6 个 REST 接口、基于数据库原子条件更新的并发领取控制、以及 `HandoverOutboxEvent` 异步同步会员 CRM 处理器（支持 `1/5/30` 分钟退避与 5 次失败告警）。

## 依赖对接点说明

- `S2-CRM`：通过 `MemberCrmClient` 协议与 `StubMemberCrmClient` 桩实现以 `contract_id` 幂等写入会员企业、联系人、会员经理归属、计划入驻日期与合同编号。
- `S2-IAM`：通过 `app/handovers/auth.py` 校验租户与角色（`advisor` / `member_manager` / `site_director`）。

## 运行与测试方法

```bash
export DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/clawhunt_2496_test
alembic upgrade head
python -m pytest -v
python scripts/export_openapi.py
```
