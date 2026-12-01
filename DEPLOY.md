# 部署与协作说明

## 结论

GitHub 托管的是代码，不运行 Python 程序。仓库可以给组员查看、克隆、提交，但 GitHub Pages 只能发布静态 HTML，跑不了 Flask，不存在"把仓库地址打开就是网站"这回事。

要让别人通过网址使用，需要把代码放到一台能运行 Python 的机器上，常见选择：

| 方案 | 成本 | 数据是否持久 | 适用 |
| --- | --- | --- | --- |
| 本机 + 局域网 | 0 | 是 | 课堂演示、答辩 |
| PythonAnywhere 免费账户 | 0 | 是（磁盘持久） | 课程项目、小范围真实使用 |
| Render / Railway | 免费层无持久盘，持久盘需付费 | 付费后是 | 想要 GitHub 自动部署 |
| 云服务器（阿里云/腾讯云） | 最低配几十元/月 | 是 | 长期正式使用 |

本项目的数据由两部分组成：`data/app.db`（SQLite）和 `storage/`（作业文件）。两者都必须落在**持久磁盘**上，否则平台重启后账号和作业全部消失。这是选平台时唯一需要先确认的事情。

## 一、上传到 GitHub

仓库已经配好 `.gitignore`，`data/`、`storage/`、`secret.key`、`.idea/`、`__pycache__/` 不会被提交。这几个目录里是真实账号、密码哈希和学生作业，不能进公开仓库。

方式一，本机装了 Git：

```powershell
cd homework-hub
git init
git add .
git commit -m "init: 作业提交系统"
git branch -M main
git remote add origin https://github.com/<你的账号>/homework-hub.git
git push -u origin main
```

方式二，没装 Git：在 GitHub 网页新建仓库，用 "uploading an existing file" 把 `app.py`、`db.py`、`storage.py`、`seed.py`、`templates/`、`static/`、`requirements.txt`、`README.md`、`start.sh`、`render.yaml`、`.gitignore` 拖进去。不要拖 `data/`、`storage/`、`.idea/`。

组员协作：仓库 Settings → Collaborators 邀请成员；日常改动走分支 + Pull Request，避免两人同时改 `app.py` 产生冲突。注意每个人本地运行时会各自生成 `data/app.db`，数据库内容不共享，改表结构的人要同步更新 `db.py` 的 `SCHEMA` 并通知其他人删库重建。

## 二、方案 A：PythonAnywhere（免费、推荐给课程项目）

1. 注册免费账号，进入 Consoles → Bash。
2. 克隆仓库并安装依赖：

```bash
git clone https://github.com/<你的账号>/homework-hub.git
cd homework-hub
mkvirtualenv --python=/usr/bin/python3.10 venv
pip install -r requirements.txt
python seed.py
```

3. Web 标签页 → Add a new web app → Manual configuration → 选择同一 Python 版本。
4. Source code 填 `/home/<用户名>/homework-hub`，Virtualenv 填 `/home/<用户名>/.virtualenvs/venv`。
5. 编辑 WSGI 配置文件（路径形如 `/var/www/<用户名>_pythonanywhere_com_wsgi.py`），内容改为：

```python
import sys, os
path = '/home/<用户名>/homework-hub'
if path not in sys.path:
    sys.path.insert(0, path)
os.environ['SECRET_KEY'] = '<换成一串随机字符>'
from app import app as application
```

6. 点 Reload，访问 `https://<用户名>.pythonanywhere.com`。

免费账户只有一个 Web App、有 CPU 配额，流量大会被限速；上传大文件可能触发平台限制，超过时页面会报 413，把作业限制调到 50 MB 以内基本够用。

## 三、方案 B：Render（GitHub 自动部署）

仓库里已有 `render.yaml`。Render 新建 Blueprint，选中仓库即可按配置创建服务。

关键配置：

- Start command：`sh start.sh`（先建演示数据，再用 waitress 启动）
- 环境变量：`SECRET_KEY` 自动生成；`HOMEWORK_DATA_DIR=/var/data`；`HOMEWORK_STORAGE_DIR=/var/data/storage`
- Disk：1 GB，挂载到 `/var/data`。这一步必须做，且需要 Starter 及以上实例类型。

免费实例没有持久盘，每次重新部署或休眠唤醒都会清空 `data` 与 `storage`，只适合演示界面，不能用来收真实作业。

其他平台（Railway、Fly.io）思路相同：设置上述三个环境变量，挂一个持久卷到 `/var/data`，启动命令用 `start.sh` 或 `waitress-serve --port=$PORT app:app`。

## 四、公网上线前必须处理

1. 改掉演示账号。`seed.py` 里的 `T001 / Teacher2026` 是公开密码，任何看到仓库的人都能登录。正式使用前删除演示数据，用脚本单独建教师账号并设置强密码。
2. 设置 `SECRET_KEY` 环境变量，不要依赖自动生成的 `data/secret.key`（重新部署后文件丢失会导致所有登录失效）。
3. 开启 HTTPS。Render 和 PythonAnywhere 默认提供，自建服务器需在 Nginx 层配置证书。
4. 备份 `data/` 与 `storage/`。SQLite 直接复制 `app.db` 即可，建议按周打包。
5. 不要开多进程。SQLite 写入串行，`waitress-serve` 保持单 worker；需要扩容时先迁移到 PostgreSQL。

## 五、验证清单

部署完成后按顺序确认：

- 首页能打开，样式正常（`static/app.css` 加载成功）
- 教师账号能登录，能新建班级
- 导入一份 CSV，学生列表出现
- 学生首次登录进入设密页，设置密码后能提交文件
- 提交后 `storage/<班级代码>/<作业目录>/` 下出现按规则命名的文件
- 教师能导出 XLSX、打包 ZIP，下载后状态变为"已下载"
- 重启服务后，账号、作业、文件仍然存在（验证持久盘）
