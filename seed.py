from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

from db import connect, init_db


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


init_db()
conn = connect()

teacher = conn.execute("SELECT * FROM users WHERE login_id = 'T001'").fetchone()
if not teacher:
    conn.execute(
        "INSERT INTO users (role, login_id, name, class_id, password_hash, must_set_password, is_active, created_at)"
        " VALUES ('teacher', 'T001', '王老师', NULL, ?, 0, 1, ?)",
        (generate_password_hash("Teacher2026"), now()))
conn.commit()

teacher = conn.execute("SELECT * FROM users WHERE login_id = 'T001'").fetchone()
klass = conn.execute("SELECT * FROM classes WHERE code = 'SE2301'").fetchone()
if not klass:
    conn.execute("INSERT INTO classes (name, code, teacher_id, created_at) VALUES (?, ?, ?, ?)",
                 ("软件工程 2301 班", "SE2301", teacher["id"], now()))
    conn.commit()
    klass = conn.execute("SELECT * FROM classes WHERE code = 'SE2301'").fetchone()

students = [("20230101", "张三"), ("20230102", "李四"), ("20230103", "王五"),
            ("20230104", "赵六"), ("20230105", "钱七")]
for sid, name in students:
    if not conn.execute("SELECT 1 FROM users WHERE login_id = ?", (sid,)).fetchone():
        conn.execute(
            "INSERT INTO users (role, login_id, name, class_id, password_hash, must_set_password, is_active, created_at)"
            " VALUES ('student', ?, ?, ?, NULL, 1, 1, ?)", (sid, name, klass["id"], now()))
conn.commit()

if not conn.execute("SELECT 1 FROM assignments WHERE class_id = ? AND folder_name = 'report2'",
                    (klass["id"],)).fetchone():
    deadline = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    conn.execute(
        "INSERT INTO assignments (class_id, title, description, allowed_ext, max_size_mb, naming_rule,"
        " folder_name, deadline, allow_late, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
        (klass["id"], "第二次课程项目报告",
         "提交课程项目报告 PDF。\n要求：封面含学号姓名，正文包含需求分析、系统设计、测试说明与截图，不少于 6 页。",
         "pdf,docx,zip", 30, "{code}_{sid}_{name}_{title}_v{version}{ext}", "report2", deadline,
         teacher["id"], now()))
    conn.commit()

conn.close()
print("演示数据已就绪：教师 T001 / Teacher2026，学生 20230101-20230105（初始无密码）")
