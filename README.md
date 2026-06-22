# 桌宠

当前仓库包含两个独立功能：
- `screen_agent`：屏幕采集与识别服务
- `knowledge_mapping`：知识库文档转换服务

## 屏幕采集

启动服务：
```bash
python run_screen_agent.py
```

默认只启动服务，不显示可见叠加层，避免抢占鼠标和窗口焦点。如果需要打开叠加层窗口，请使用：

```bash
python run_screen_agent.py --overlay
```

接口：
- `GET /health`
- `GET /capture`

## 知识库转换

将知识库中的 `PPT/PPTX`、`Word/DOC/DOCX`、`PDF` 转换为 `JSON + Markdown`：
```bash
python run_knowledge_mapping.py
```

默认行为：
- 源目录默认是当前工作目录下的 `知识库`
- 输出目录默认写入源目录下的 `_converted`
- 结果会按课程名分层保存
- 每个源文件都会生成一份 `JSON` 和一份 `Markdown`

可选参数：

- `--input-root`：指定源知识库根目录
- `--output-root`：指定输出根目录

示例：
```bash
python run_knowledge_mapping.py --input-root 知识库 --output-root 知识库/_converted
```

## 输出说明

转换结果会按课程目录组织，目录内主要包含：
- `json/`：每个源文件对应的 `JSON`
- `markdown/`：每个源文件对应的 `Markdown`
- `resources/`：资源索引
- `assets/`：抽取出来的资源文件

## 说明

- 当前版本的 `knowledge_mapping` 已支持课程名分层、块级结构、资源占位和 PDF OCR 兜底。
- 如果你只想看转换后的正文，优先看 Markdown。
- 如果你要追溯原始内容或块 ID，优先看 JSON。
