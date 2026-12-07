# 修理咖啡馆志愿者结对班次的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`recommend-repair-team` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-volunteer-roster` | `accepted`、`quarantined` |
| 2 | `publish-volunteer-roster` | `epoch`、`revision` |
| 3 | `inspect-repair-roster-capacity` | `epoch` |
| 4 | `recommend-repair-team` | `status`、`epoch`、`watermark` |
| 5 | `dispatch-repair-team` | `active`、`commitment_id`、`epoch` |
| 6 | `post-volunteer-absence` | `watermark` |
| 7 | `inspect-repair-dispatch` | `review_required`、`impediments` |
| 8 | `dispatch-repair-team` | HTTP 409 |
| 9 | `recommend-repair-team` | `status`、`watermark` |
| 10 | `cancel-repair-dispatch` | `active` |
| 11 | `post-volunteer-absence` | `watermark` |
| 12 | `recommend-repair-team` | `status`、`watermark` |
