# sjzl-csdata-exporter（采集数据导出工具）

数据治理配套工具，用于按供电单位与台区编号从 PostgreSQL 数据库查询台区信息（`tqxx`）和用户信息（`yhxx`），并导出为 AES-256 加密 ZIP 压缩包。

## 目录结构

```text
sjzl-csdata-exporter/
├── main.py                       # 启动入口（供本地运行与 PyInstaller 打包）
├── sjzl-csdata-exporter.spec       # PyInstaller 打包配置
├── packaging/
│   └── build.bat                 # 一键打包脚本（产物输出到 dist/）
├── src/sjzl_csdata_exporter/
│   ├── __init__.py
│   ├── app.py                    # 应用入口与 Windows HiDPI 适配
│   ├── config.py                 # 常量、SQL 与 Windows DPAPI 加密配置读写
│   ├── exporter.py               # 数据库查询与 AES-256 加密打包逻辑
│   └── ui.py                     # Tkinter 图形界面
├── tests/
│   └── test_exporter.py          # 核心逻辑单元测试
├── pyproject.toml
├── requirements.txt
└── requirements-build.txt
```

## 日常使用

1. 运行程序（双击 `dist\采集数据导出工具.exe`，或源码运行 `python main.py`）。
2. 首次使用点击 **配置**，填写数据库连接信息、压缩包密码和导出文件夹，点 **测试连接** 后 **保存**。
   - 配置通过 Windows DPAPI 加密保存在 `%APPDATA%\采集数据导出工具\settings.bin`，与原版完全兼容，无需重新填写已有配置。
3. 在上方选择供电单位，输入单个或多个台区编号（支持逗号、分号、空格分隔），按回车或点 **添加** 自动查库校验。
4. 选中任务后可按 `Delete` 键或点 **删除所选** 移除；点击 **开始导出** 即可批量生成 `{台区名称}-采集数据.zip`，导出过程中支持点击 **取消导出**。

## 开发与打包

```powershell
# 安装依赖并运行
pip install -r requirements.txt
python main.py

# 运行单元测试
python -m unittest discover -s tests

# 一键打包（输出 dist\采集数据导出工具.exe）
packaging\build.bat
```
