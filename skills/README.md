# Bundled skills

These are the skills the SellerOS boards depend on (ASIN audit, ad-report audit,
Listing analysis). They are **seeded into `SKILLS_ROOT` (`{data_dir}/skills/`) on
every server startup, never overwriting an existing skill** — see
`server/app/core/skill_paths.py::seed_bundled_skills`.

So a fresh install gets them automatically; if you edit a skill in 「Skill 中心」
the on-disk copy wins and is never clobbered by this bundle.

Layout mirrors `SKILLS_ROOT`: `<category>/<skill-name>/SKILL.md` (+ assets).

| Skill | Used by |
|---|---|
| `amazon/amazon-asin-cosmo-rufus-audit` | 外部执行器的 ASIN 审计与 Listing 分析。SellerAgent 审计入口另用内置 amazon.asin_cosmo_rufus_audit |
| `amazon/zach-search-term-report-analyzer` | 分析工具 → 广告审计 |
| `amazon/amazon-listing-creative` | Listing 工作台 → AI 分析/文案/图片提示词 |
| `amazon/amazon-ad-campaign-optimization-xlsx` | 广告优化（xlsx 批量表） |

在「技能中心 → 管理 → 更新与保留策略」查看内置版本和文件差异。仅在用户选择更新后才创建快照并替换已确认的旧版文件。存在本地编辑时保留当前目录，按差异手工合并。新版本发布时在 server/app/services/skill_bundle_baseline.json 保留上一版原件的 SHA-256 校验值。
