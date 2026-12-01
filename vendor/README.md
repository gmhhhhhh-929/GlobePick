# 公共服务分发包

这里保存由唯一公共源码构建的 Python wheel，供独立 clone 安装；业务代码仍在课程仓库的 `公共工程/commerce-service` 和 `公共工程/knowledge-service` 维护。两个 Agent 经 SDK 调用同一交易中心，不因此建立两套订单实现或运行数据库。

`shared-packages.json` 记录发行名称、版本、源码文件指纹和 wheel 内每个文件的指纹。分发范围仅为包描述、公共代码及包内参考资料，不含本机配置、订单、令牌或模型缓存。

维护者在公共工程修改并验收后更新分发：

```bash
python scripts/sync_shared_packages.py --source-root /绝对路径/公共工程
uv lock
python scripts/sync_shared_packages.py --check --source-root /绝对路径/公共工程
```

独立 clone 无需公共源码目录，可直接验证本次发行：

```bash
python scripts/sync_shared_packages.py --check
uv sync --frozen --extra local
```

不要编辑或解包覆盖 wheel 中的业务实现。升级时同步源指纹、分发包、锁文件并完成安装验证；需要联合开发时另建工作环境，以 editable 方式安装公共工程。包内目录是合成参考资料，不能自动当成商家真实库存与成交记录。
