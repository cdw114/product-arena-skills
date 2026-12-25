# 运行时契约与核验
- Linux 容器默认路径：`${SKILL_DIR:-/skills/weekly-skill}`、`${INPUT_DIR:-/input}`（探测 `resources.yaml`）、`${WORK_DIR:-/app/work}`、`${OUTPUT_DIR:-/app/output}`。
- 契约与复现：额外文件须经 `plan_patch.json["extra_files"]`（展开 `{{M:...}}` 并注入复跑脚本），自定义嵌套字段支持 `extra_fields` 与 `$from` `contract_bindings`；`verify` 严核 Schema、重复键、`case_id` 类型、CI 中点自洽与 SHA-256，支持 `/tmp` 隔离复跑。
