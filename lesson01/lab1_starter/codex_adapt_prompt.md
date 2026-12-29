# 用 Codex、Antigravity 或 WorkBuddy 的同学：让它自动适配

本课程的材料按 Claude Code 组织（`CLAUDE.md`、`.claude/skills/`、`.claude/agents/`）。Codex 的项目说明文件叫 `AGENTS.md`，写法基本相同。不需要手工改，让 Codex 自己适配即可。

在项目根目录启动 Codex，把下面这段交给它：

```
读取当前项目的 CLAUDE.md。如果还没有，就以 CLAUDE.md.template 为起点，
先向我确认项目的原始数据目录、软件版本和产出规则，再生成 AGENTS.md。
如果项目已有 .claude/skills/ 或 .claude/agents/，也请读取。
把已有的 skill 复制到 .agents/skills/，按需要改写成你可以调用的形式。
不要修改任何原文件。
最后列出你无法等价迁移的部分，以及原因。
```

最后一句很关键：要求它说出哪些地方迁移不了。

完成后，用和 Claude Code 一样的方法确认：退出、重新启动 Codex，问它一个只有读过 AGENTS.md 才能回答的问题。

## Antigravity

Google 的 Antigravity 读项目根目录的 `AGENTS.md` 和 `GEMINI.md`，项目级 skill 放在 `.agents/skills/<名字>/SKILL.md`。用 Antigravity 打开项目文件夹，把上面那段提示交给它即可。文件位置见 [Antigravity 官方文档](https://antigravity.google/docs/customization-discovery/)。

## WorkBuddy

腾讯的 WorkBuddy 也有自己的 skill 体系。可以把上面那段提示交给它，让它按自己的规则文件格式改写，同样要求它列出迁移不了的部分。

这些工具更新很快，文件位置以它们当前的官方文档为准。
