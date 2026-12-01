# 电商听写合成回归集

500 个不同的短句都有可播放 FLAC 文件，合计 25 分 36 秒。每类 10 个句型家族、每家族 10 句。每类按家族分为 20 条开发和 80 条留出。清单包括逐句参考文本、原句中出现的品牌／金额／目的地等词项、否定／改口后的结构化约束、相对音频路径、语速以及叠加噪声的信噪比。

| 类型 | 样例 | 数量 |
| --- | --- | ---: |
| 普通选购 | 家里已经有一件通勤背包，想再选个有保修的。 | 100 |
| 品牌中英混说 | Sony 的降噪耳机有国行版本吗？ | 100 |
| 预算／数量／型号 | 我要一件通勤背包，总共最多一百二十元。 | 100 |
| 否定／改口 | 通勤背包别寄上海，改寄北京。 | 100 |
| 声学干扰 | 我在车站，想买白色的通勤背包。 | 100 |

音频由本地 MeloTTS 中文模型生成，使用单一女声。声学组按记录的信噪比加入可复现的白噪声，并改变语速。该组适合测试抗噪，实际不同说话人、方言口音、硬件采音和环境噪声需要另采真人数据。原公开 5.55 秒样本继续作为链路对照。生成模型的来源与许可见 [MeloTTS 模型卡](https://huggingface.co/myshell-ai/MeloTTS-Chinese)、[ONNX 转换包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo-tts-zh_en.tar.bz2)及[随包许可](MeloTTS-LICENSE.txt)。

## 核验和评分

在工程根目录使用语音虚拟环境运行。默认核验所有文件的 SHA-256、解码、采样率、唯一性、家族切分与数量。评分时先做 Unicode NFKC、忽略标点和大小写，按各组累计编辑距离除以累计参考字符数计算 CER；中文数词与阿拉伯数字保留原写法，字段语义匹配率需另行评估。

```bash
.venv-speech/bin/python scripts/eval/speech/evaluate.py
.venv-speech/bin/python scripts/eval/speech/evaluate.py --local-worker --one-per-category --output /tmp/globex-asr-smoke.json
.venv-speech/bin/python scripts/eval/speech/evaluate.py --split holdout --predictions predictions.jsonl --output /tmp/globex-asr-holdout.json
```

预测文件每行包含 `id` 和 `text`，必须覆盖所选切分。也可通过 `--local-worker --split holdout` 对本机 18086 端口已启动的识别模型逐条送入 PCM，执行完整留出集。

## 复现来源

现成的 FLAC 文件可以直接交给任何支持该格式的 ASR。重新合成需要独立环境，本次使用 sherpa-onnx 2.0.1、numpy 2.4.6、scipy 1.17.1、soundfile 0.14.0。ONNX 转换包的 SHA-256 为 `e58351ed7149f290a54534538badd4077cdbe6fddc964b24d0bee870415d1514`，其中 `model.onnx` 为 `bf30582eb1b012250a35b1a4a80e7dfbcf8485e7bb9de0d95efbbeef0e4ad86d`。

```bash
python3 scripts/eval/speech/build.py
python3 scripts/eval/speech/render.py --model-dir /path/to/vits-melo-tts-zh_en
```

合成器内部有随机性。重新合成会产生新波形，比较模型时使用当前清单和 `audio.sha256` 对应的冻结文件。
