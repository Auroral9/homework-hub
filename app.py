import io
import os
import re
import secrets
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from werkzeug.security import check_password_hash, generate_password_hash

import storage
from db import DATA_DIR, connect, init_db

BASE_DIR = Path(__file__).resolve().parent


def load_secret():
    value = os.environ.get("SECRET_KEY")
    if value:
        return value
    path = DATA_DIR / "secret.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    value = secrets.token_hex(32)
    path.write_text(value, encoding="utf-8")
    return value


app = Flask(__name__)
app.config["SECRET_KEY"] = load_secret()
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
app.config["JSON_AS_ASCII"] = False


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(value):
    try:
        return datetime.strptime(value.replace("T", " ")[:16], "%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return None


def log(action, target_type=None, target_id=None, detail="", actor=None):
    user = actor or g.get("user")
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO operation_logs (actor_id, actor_role, action, target_type, target_id, detail, ip, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user["id"] if user else None, user["role"] if user else "guest", action,
             target_type, target_id, detail, request.remote_addr, now()))
        conn.commit()
    finally:
        conn.close()


@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        conn = connect()
        row = conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone()
        conn.close()
        if row:
            g.user = row
        else:
            session.clear()
    if request.method == "POST":
        token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
        if not token or not secrets.compare_digest(token, session.get("csrf", "")):
            abort(400)


@app.context_processor
def inject_globals():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return {"csrf_token": lambda: session["csrf"], "user": g.get("user"), "now_text": now()}


def login_required(role=None):
    def wrapper(view):
        def inner(*args, **kwargs):
            if not g.user:
                return redirect(url_for("login"))
            if role and g.user["role"] != role:
                abort(403)
            return view(*args, **kwargs)
        inner.__name__ = view.__name__
        return inner
    return wrapper


def my_class(class_id):
    conn = connect()
    row = conn.execute("SELECT * FROM classes WHERE id = ? AND teacher_id = ?",
                       (class_id, g.user["id"])).fetchone()
    conn.close()
    if not row:
        abort(404)
    return row


def pwd_error(password):
    if len(password) < 8 or len(password) > 32:
        return "密码长度需为 8-32 位"
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "密码需同时包含字母和数字"
    if password.lower() in {"12345678", "password", "abcd1234"}:
        return "密码过于简单"
    return None


@app.route("/")
def login():
    if g.user:
        return redirect(url_for("teacher_home" if g.user["role"] == "teacher" else "student_home"))
    return render_template("login.html")


@app.post("/login")
def login_post():
    login_id = request.form.get("login_id", "").strip()
    password = request.form.get("password", "")
    conn = connect()
    row = conn.execute("SELECT * FROM users WHERE login_id = ? AND is_active = 1", (login_id,)).fetchone()
    conn.close()
    if not row:
        flash("账号或密码错误", "err")
        return redirect(url_for("login"))
    if row["must_set_password"] and not row["password_hash"]:
        session.clear()
        session["pending_uid"] = row["id"]
        return redirect(url_for("first_password"))
    if not row["password_hash"] or not check_password_hash(row["password_hash"], password):
        flash("账号或密码错误", "err")
        return redirect(url_for("login"))
    session.clear()
    session["uid"] = row["id"]
    session["csrf"] = secrets.token_urlsafe(24)
    log("login", "user", row["id"], f"{row['login_id']} 登录成功", actor=row)
    return redirect(url_for("teacher_home" if row["role"] == "teacher" else "student_home"))


@app.route("/first-password", methods=["GET", "POST"])
def first_password():
    uid = session.get("pending_uid")
    if not uid:
        return redirect(url_for("login"))
    conn = connect()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    conn.close()
    if not row:
        session.clear()
        return redirect(url_for("login"))
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        error = pwd_error(password)
        if error:
            flash(error, "err")
        elif password != confirm:
            flash("两次输入的密码不一致", "err")
        else:
            conn = connect()
            conn.execute("UPDATE users SET password_hash = ?, must_set_password = 0 WHERE id = ?",
                         (generate_password_hash(password), uid))
            conn.commit()
            conn.close()
            session.clear()
            session["uid"] = uid
            session["csrf"] = secrets.token_urlsafe(24)
            log("set_password", "user", uid, "首次设置密码", actor=row)
            return redirect(url_for("teacher_home" if row["role"] == "teacher" else "student_home"))
    return render_template("first_password.html", account=row)


@app.get("/logout")
def logout():
    if g.user:
        log("logout", "user", g.user["id"], "退出登录")
    session.clear()
    return redirect(url_for("login"))


@app.get("/teacher")
@login_required("teacher")
def teacher_home():
    conn = connect()
    classes = conn.execute("SELECT * FROM classes WHERE teacher_id = ? ORDER BY id", (g.user["id"],)).fetchall()
    assignments = conn.execute(
        "SELECT a.*, c.name AS class_name, c.code AS class_code,"
        " (SELECT COUNT(*) FROM users u WHERE u.class_id = a.class_id AND u.role = 'student' AND u.is_active = 1) AS total,"
        " (SELECT COUNT(DISTINCT s.student_id) FROM submissions s WHERE s.assignment_id = a.id AND s.status = 'active' AND s.is_current = 1) AS submitted"
        " FROM assignments a JOIN classes c ON c.id = a.class_id"
        " WHERE c.teacher_id = ? ORDER BY a.id DESC", (g.user["id"],)).fetchall()
    conn.close()
    return render_template("teacher/home.html", classes=classes, assignments=assignments)


@app.post("/teacher/classes")
@login_required("teacher")
def create_class():
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    if not name or not re.fullmatch(r"[A-Za-z0-9_-]{2,20}", code):
        flash("班级名称不能为空，班级代码需为 2-20 位字母、数字、下划线或短横线", "err")
        return redirect(url_for("teacher_home"))
    conn = connect()
    try:
        conn.execute("INSERT INTO classes (name, code, teacher_id, created_at) VALUES (?, ?, ?, ?)",
                     (name, code, g.user["id"], now()))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        flash(f"班级代码 {code} 已被占用", "err")
        return redirect(url_for("teacher_home"))
    conn.close()
    log("create_class", "class", None, f"新建班级 {name}({code})")
    flash("班级创建成功", "ok")
    return redirect(url_for("teacher_home"))


@app.get("/teacher/class/<int:cid>")
@login_required("teacher")
def teacher_class(cid):
    klass = my_class(cid)
    conn = connect()
    students = conn.execute("SELECT * FROM users WHERE class_id = ? AND role = 'student' ORDER BY login_id",
                            (cid,)).fetchall()
    assignments = conn.execute(
        "SELECT a.*,"
        " (SELECT COUNT(DISTINCT s.student_id) FROM submissions s WHERE s.assignment_id = a.id AND s.status = 'active' AND s.is_current = 1) AS submitted"
        " FROM assignments a WHERE a.class_id = ? ORDER BY a.id DESC", (cid,)).fetchall()
    conn.close()
    issues = session.pop("import_issues", None)
    return render_template("teacher/class.html", klass=klass, students=students, assignments=assignments,
                           issues=issues)


@app.get("/teacher/import-template")
@login_required("teacher")
def import_template():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "学生名单"
    ws.append(["学号", "姓名"])
    ws.append(["20230101", "张三"])
    ws.append(["20230102", "李四"])
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 14
    for cell in ws[1]:
        cell.font = Font(bold=True)
    return xlsx_response(wb, "学生名单导入模板.xlsx")


def read_rows(file_storage):
    filename = file_storage.filename or ""
    ext = storage.ext_of(filename)
    if ext == "csv":
        raw = file_storage.read()
        for encoding in ("utf-8-sig", "gbk", "utf-8"):
            try:
                text = raw.decode(encoding)
                return list(csv_rows(text))
            except UnicodeDecodeError:
                continue
        raise ValueError("CSV 编码无法识别，请另存为 UTF-8 或使用 xlsx")
    if ext in {"xlsx", "xlsm"}:
        wb = openpyxl.load_workbook(file_storage, read_only=True, data_only=True)
        ws = wb.active
        return [[("" if c is None else str(c)).strip() for c in row] for row in ws.iter_rows(values_only=True)]
    raise ValueError("仅支持 .csv 或 .xlsx 文件")


def csv_rows(text):
    import csv
    return csv.reader(io.StringIO(text))


@app.post("/teacher/class/<int:cid>/import")
@login_required("teacher")
def import_students(cid):
    klass = my_class(cid)
    file = request.files.get("file")
    if not file or not file.filename:
        flash("请选择要导入的名单文件", "err")
        return redirect(url_for("teacher_class", cid=cid))
    try:
        rows = read_rows(file)
    except ValueError as exc:
        flash(str(exc), "err")
        return redirect(url_for("teacher_class", cid=cid))

    conn = connect()
    created = updated = 0
    skipped = []
    seen = set()
    for index, row in enumerate(rows, start=1):
        if not row or not "".join(str(c) for c in row).strip():
            continue
        sid = str(row[0]).strip() if len(row) > 0 else ""
        name = str(row[1]).strip() if len(row) > 1 else ""
        if index == 1 and (sid in {"学号", "student_id", "sid"} or name in {"姓名", "name"}):
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,30}", sid):
            skipped.append(f"第 {index} 行：学号「{sid}」格式不正确")
            continue
        if not name or len(name) > 20:
            skipped.append(f"第 {index} 行：姓名不能为空且不超过 20 字")
            continue
        if sid in seen:
            skipped.append(f"第 {index} 行：学号 {sid} 在本文件中重复")
            continue
        seen.add(sid)
        existing = conn.execute("SELECT * FROM users WHERE login_id = ?", (sid,)).fetchone()
        if existing:
            if existing["role"] != "student" or existing["class_id"] != cid:
                skipped.append(f"第 {index} 行：学号 {sid} 已属于其他班级或账号类型冲突")
                continue
            if existing["name"] != name:
                conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, existing["id"]))
                updated += 1
            continue
        conn.execute(
            "INSERT INTO users (role, login_id, name, class_id, password_hash, must_set_password, is_active, created_at)"
            " VALUES ('student', ?, ?, ?, NULL, 1, 1, ?)", (sid, name, cid, now()))
        created += 1
    conn.commit()
    conn.close()
    log("import_students", "class", cid, f"导入名单：新增 {created}，更新 {updated}，跳过 {len(skipped)}")
    flash(f"导入完成：新增 {created} 人，更新 {updated} 人，跳过 {len(skipped)} 行", "ok" if created else "err")
    if skipped:
        session["import_issues"] = skipped[:20]
    return redirect(url_for("teacher_class", cid=cid))


@app.post("/teacher/student/<int:uid>/reset")
@login_required("teacher")
def reset_password(uid):
    conn = connect()
    row = conn.execute("SELECT * FROM users WHERE id = ? AND role = 'student'", (uid,)).fetchone()
    conn.close()
    if not row or row["class_id"] is None:
        abort(404)
    my_class(row["class_id"])
    conn = connect()
    conn.execute("UPDATE users SET password_hash = NULL, must_set_password = 1 WHERE id = ?", (uid,))
    conn.commit()
    conn.close()
    log("reset_password", "user", uid, f"重置学生 {row['login_id']} 的密码")
    flash(f"已重置 {row['name']}（{row['login_id']}）的密码，下次登录需重新设置", "ok")
    return redirect(url_for("teacher_class", cid=row["class_id"]))


@app.route("/teacher/class/<int:cid>/assignment/new", methods=["GET", "POST"])
@login_required("teacher")
def assignment_new(cid):
    klass = my_class(cid)
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        exts = request.form.getlist("allowed_ext")
        rule = request.form.get("naming_rule", "").strip()
        folder = request.form.get("folder_name", "").strip() or title
        deadline_text = request.form.get("deadline", "")
        deadline = parse_dt(deadline_text)
        try:
            max_size = int(request.form.get("max_size_mb", "20"))
        except ValueError:
            max_size = 0
        if not title or not description:
            flash("作业标题和作业要求不能为空", "err")
        elif not exts or any(e not in storage.ALLOWED_EXT for e in exts):
            flash("请选择至少一种合法的文件类型", "err")
        elif not deadline:
            flash("请设置有效的截止时间", "err")
        elif not (1 <= max_size <= 100):
            flash("单文件大小上限需在 1-100 MB 之间", "err")
        elif "{sid}" not in rule and "{name}" not in rule:
            flash("自动命名规则必须包含 {sid} 或 {name}，否则无法区分学生", "err")
        elif not re.fullmatch(r"[\w\-{}/.]+", rule):
            flash("命名规则包含非法字符", "err")
        else:
            conn = connect()
            base_folder = storage.sanitize(folder, 60)
            final_folder = base_folder
            index = 2
            while conn.execute("SELECT 1 FROM assignments WHERE class_id = ? AND folder_name = ?",
                               (cid, final_folder)).fetchone():
                final_folder = f"{base_folder}_{index}"
                index += 1
            conn.execute(
                "INSERT INTO assignments (class_id, title, description, allowed_ext, max_size_mb, naming_rule,"
                " folder_name, deadline, allow_late, created_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, title, description, ",".join(exts), max_size, rule, final_folder,
                 deadline.strftime("%Y-%m-%d %H:%M"), 1 if request.form.get("allow_late") else 0,
                 g.user["id"], now()))
            conn.commit()
            conn.close()
            log("create_assignment", "assignment", None, f"新建作业《{title}》")
            flash(f"作业已发布，文件保存目录：storage/{klass['code']}/{final_folder}/", "ok")
            return redirect(url_for("teacher_class", cid=cid))
    preview = storage.DEFAULT_RULE
    return render_template("teacher/assignment_new.html", klass=klass,
                           allowed_ext=sorted(storage.ALLOWED_EXT), default_rule=preview)


@app.get("/teacher/assignment/<int:aid>")
@login_required("teacher")
def teacher_assignment(aid):
    conn = connect()
    assignment = conn.execute("SELECT a.*, c.name AS class_name, c.code AS class_code, c.id AS class_id"
                              " FROM assignments a JOIN classes c ON c.id = a.class_id WHERE a.id = ?",
                              (aid,)).fetchone()
    conn.close()
    if not assignment:
        abort(404)
    my_class(assignment["class_id"])
    conn = connect()
    submissions = conn.execute(
        "SELECT s.*, u.login_id, u.name FROM submissions s JOIN users u ON u.id = s.student_id"
        " WHERE s.assignment_id = ? AND s.status = 'active' AND s.is_current = 1 ORDER BY u.login_id",
        (aid,)).fetchall()
    missing = conn.execute(
        "SELECT u.login_id, u.name,"
        " (SELECT MAX(x.deleted_at) FROM submissions x WHERE x.assignment_id = ? AND x.student_id = u.id AND x.status = 'deleted') AS deleted_at"
        " FROM users u WHERE u.class_id = ? AND u.role = 'student' AND u.is_active = 1"
        " AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = ? AND s.student_id = u.id"
        " AND s.status = 'active' AND s.is_current = 1) ORDER BY u.login_id",
        (aid, assignment["class_id"], aid)).fetchall()
    total = conn.execute("SELECT COUNT(*) AS n FROM users WHERE class_id = ? AND role = 'student' AND is_active = 1",
                         (assignment["class_id"],)).fetchone()["n"]
    pending_download = sum(1 for s in submissions if not s["last_downloaded_at"])
    conn.close()
    return render_template("teacher/assignment.html", assignment=assignment, submissions=submissions,
                           missing=missing, total=total, pending_download=pending_download)


def assignment_students(conn, aid):
    rows = conn.execute(
        "SELECT u.id, u.login_id, u.name FROM users u WHERE u.class_id ="
        " (SELECT class_id FROM assignments WHERE id = ?) AND u.role = 'student' AND u.is_active = 1"
        " ORDER BY u.login_id", (aid,)).fetchall()
    return rows


@app.get("/teacher/submission/<int:sid>/download")
@login_required("teacher")
def teacher_download(sid):
    conn = connect()
    row = conn.execute("SELECT s.*, a.class_id, a.folder_name, c.code AS class_code, c.teacher_id,"
                       " a.title AS assignment_title, u.login_id, u.name"
                       " FROM submissions s JOIN assignments a ON a.id = s.assignment_id"
                       " JOIN classes c ON c.id = a.class_id JOIN users u ON u.id = s.student_id"
                       " WHERE s.id = ?", (sid,)).fetchone()
    if not row or row["status"] != "active":
        conn.close()
        abort(404)
    if row["teacher_id"] != g.user["id"]:
        conn.close()
        abort(403)
    path = storage.STORAGE_DIR / row["rel_path"]
    if not path.exists():
        conn.close()
        abort(404)
    conn.execute("UPDATE submissions SET download_count = download_count + 1, last_downloaded_at = ?,"
                 " last_downloaded_by = ? WHERE id = ?", (now(), g.user["id"], sid))
    conn.commit()
    conn.close()
    log("download_submission", "submission", sid, f"下载 {row['login_id']} 的 {row['stored_name']}")
    return send_file(path, as_attachment=True, download_name=row["stored_name"])


def xlsx_response(wb, filename):
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name=filename,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def style_sheet(ws, widths):
    fill = PatternFill("solid", fgColor="E8EEF7")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.freeze_panes = "A2"


@app.get("/teacher/assignment/<int:aid>/export")
@login_required("teacher")
def export_assignment(aid):
    kind = request.args.get("kind", "records")
    conn = connect()
    assignment = conn.execute("SELECT a.*, c.code AS class_code, c.teacher_id FROM assignments a"
                              " JOIN classes c ON c.id = a.class_id WHERE a.id = ?", (aid,)).fetchone()
    if not assignment:
        conn.close()
        abort(404)
    if assignment["teacher_id"] != g.user["id"]:
        conn.close()
        abort(403)
    wb = openpyxl.Workbook()
    ws = wb.active
    if kind == "missing":
        ws.title = "未提交名单"
        ws.append(["学号", "姓名", "班级", "作业", "截止时间", "当前状态"])
        rows = conn.execute(
            "SELECT u.login_id, u.name,"
            " (SELECT MAX(x.deleted_at) FROM submissions x WHERE x.assignment_id = ? AND x.student_id = u.id"
            "  AND x.status = 'deleted') AS deleted_at"
            " FROM users u WHERE u.class_id = ? AND u.role = 'student' AND u.is_active = 1"
            " AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = ? AND s.student_id = u.id"
            "  AND s.status = 'active' AND s.is_current = 1) ORDER BY u.login_id",
            (aid, assignment["class_id"], aid)).fetchall()
        for row in rows:
            state = "已删除，待重新提交" if row["deleted_at"] else "未提交"
            ws.append([row["login_id"], row["name"], assignment["class_code"], assignment["title"],
                       assignment["deadline"], state])
        style_sheet(ws, [16, 14, 14, 26, 18, 20])
        conn.close()
        log("export_missing", "assignment", aid, f"导出未提交名单 {len(rows)} 人")
        return xlsx_response(wb, f"{assignment['class_code']}_{assignment['folder_name']}_未提交名单.xlsx")
    ws.title = "提交记录"
    ws.append(["学号", "姓名", "作业", "版本", "存储文件名", "原始文件名", "大小(KB)",
               "提交时间", "SHA256", "回执号", "下载次数", "最近下载时间", "备注"])
    rows = conn.execute(
        "SELECT s.*, u.login_id, u.name FROM submissions s JOIN users u ON u.id = s.student_id"
        " WHERE s.assignment_id = ? AND s.status = 'active' AND s.is_current = 1 ORDER BY u.login_id",
        (aid,)).fetchall()
    for row in rows:
        ws.append([row["login_id"], row["name"], assignment["title"], row["version"], row["stored_name"],
                   row["original_name"], round(row["size"] / 1024, 1), row["created_at"],
                   row["sha256"], row["receipt_no"], row["download_count"],
                   row["last_downloaded_at"] or "未下载", ""])
    style_sheet(ws, [14, 12, 24, 8, 34, 26, 10, 20, 66, 22, 10, 20, 16])
    conn.close()
    log("export_records", "assignment", aid, f"导出提交记录 {len(rows)} 条")
    return xlsx_response(wb, f"{assignment['class_code']}_{assignment['folder_name']}_提交记录.xlsx")


@app.get("/teacher/assignment/<int:aid>/bundle")
@login_required("teacher")
def bundle(aid):
    scope = request.args.get("scope", "new")
    conn = connect()
    assignment = conn.execute("SELECT a.*, c.code AS class_code, c.teacher_id FROM assignments a"
                              " JOIN classes c ON c.id = a.class_id WHERE a.id = ?", (aid,)).fetchone()
    if not assignment:
        conn.close()
        abort(404)
    if assignment["teacher_id"] != g.user["id"]:
        conn.close()
        abort(403)
    sql = ("SELECT s.*, u.login_id, u.name FROM submissions s JOIN users u ON u.id = s.student_id"
           " WHERE s.assignment_id = ? AND s.status = 'active' AND s.is_current = 1")
    if scope == "new":
        sql += " AND s.last_downloaded_at IS NULL"
    sql += " ORDER BY u.login_id"
    rows = conn.execute(sql, (aid,)).fetchall()
    if not rows:
        conn.close()
        flash("没有需要打包的提交记录", "err")
        return redirect(url_for("teacher_assignment", aid=aid))
    buffer = io.BytesIO()
    included = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for row in rows:
            path = storage.STORAGE_DIR / row["rel_path"]
            if path.exists():
                archive.write(path, arcname=row["stored_name"])
                included.append(row["id"])
    buffer.seek(0)
    conn.executemany("UPDATE submissions SET download_count = download_count + 1, last_downloaded_at = ?,"
                     " last_downloaded_by = ? WHERE id = ?",
                     [(now(), g.user["id"], sid) for sid in included])
    conn.commit()
    conn.close()
    log("download_bundle", "assignment", aid, f"打包下载 {len(included)} 份（范围：{scope}）")
    label = "未下载" if scope == "new" else "全部"
    return send_file(buffer, as_attachment=True, mimetype="application/zip",
                     download_name=f"{assignment['class_code']}_{assignment['folder_name']}_{label}_{datetime.now():%Y%m%d%H%M}.zip")


@app.get("/teacher/logs")
@login_required("teacher")
def teacher_logs():
    conn = connect()
    class_ids = [r["id"] for r in conn.execute("SELECT id FROM classes WHERE teacher_id = ?",
                                              (g.user["id"],)).fetchall()]
    logs = conn.execute(
        "SELECT l.*, u.name AS actor_name, u.login_id AS actor_login FROM operation_logs l"
        " LEFT JOIN users u ON u.id = l.actor_id"
        " WHERE l.actor_id = ? OR l.actor_role = 'guest'"
        " OR (l.actor_role = 'student' AND l.actor_id IN (SELECT id FROM users WHERE class_id IN"
        " (SELECT id FROM classes WHERE teacher_id = ?)))"
        " ORDER BY l.id DESC LIMIT 300", (g.user["id"], g.user["id"])).fetchall()
    conn.close()
    return render_template("teacher/logs.html", logs=logs, class_ids=class_ids)


@app.get("/student")
@login_required("student")
def student_home():
    conn = connect()
    klass = conn.execute("SELECT * FROM classes WHERE id = ?", (g.user["class_id"],)).fetchone() if g.user["class_id"] else None
    assignments = conn.execute(
        "SELECT a.*, c.name AS class_name, c.code AS class_code,"
        " s.id AS submission_id, s.stored_name, s.version, s.created_at AS submitted_at, s.receipt_no"
        " FROM assignments a JOIN classes c ON c.id = a.class_id"
        " LEFT JOIN submissions s ON s.assignment_id = a.id AND s.student_id = ?"
        "  AND s.status = 'active' AND s.is_current = 1"
        " WHERE a.class_id = ? ORDER BY a.deadline DESC", (g.user["id"], g.user["class_id"])).fetchall()
    conn.close()
    return render_template("student/home.html", klass=klass, assignments=assignments, current=now())


@app.get("/student/assignment/<int:aid>")
@login_required("student")
def student_assignment(aid):
    conn = connect()
    assignment = conn.execute("SELECT a.*, c.name AS class_name, c.code AS class_code FROM assignments a"
                              " JOIN classes c ON c.id = a.class_id WHERE a.id = ?",
                              (aid,)).fetchone()
    if not assignment or assignment["class_id"] != g.user["class_id"]:
        conn.close()
        abort(404)
    current_sub = conn.execute(
        "SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ? AND status = 'active'"
        " AND is_current = 1 ORDER BY version DESC", (aid, g.user["id"])).fetchone()
    history = conn.execute(
        "SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ? AND status = 'active'"
        " AND is_current = 0 ORDER BY version DESC", (aid, g.user["id"])).fetchall()
    deleted = conn.execute(
        "SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ? AND status = 'deleted'"
        " ORDER BY version DESC", (aid, g.user["id"])).fetchall()
    conn.close()
    ext_list = assignment["allowed_ext"].split(",")
    can_submit = now()[:16] <= assignment["deadline"] or bool(assignment["allow_late"])
    return render_template("student/assignment.html", assignment=assignment, submission=current_sub,
                           history=history, deleted=deleted, ext_list=ext_list, current=now(),
                           can_submit=can_submit)


@app.post("/student/assignment/<int:aid>/submit")
@login_required("student")
def submit(aid):
    conn = connect()
    assignment = conn.execute("SELECT a.*, c.name AS class_name, c.code AS class_code, c.id AS class_id"
                              " FROM assignments a JOIN classes c ON c.id = a.class_id WHERE a.id = ?",
                              (aid,)).fetchone()
    if not assignment or assignment["class_id"] != g.user["class_id"]:
        conn.close()
        abort(404)
    file = request.files.get("file")
    deadline_passed = now()[:16] > assignment["deadline"]
    ext = storage.ext_of(file.filename) if file else ""
    size_mb = 0
    if file and file.filename:
        file.stream.seek(0, os.SEEK_END)
        size_mb = file.stream.tell() / (1024 * 1024)
        file.stream.seek(0)
    if not file or not file.filename:
        error = "请选择要提交的文件"
    elif deadline_passed and not assignment["allow_late"]:
        error = f"已超过截止时间 {assignment['deadline']}，本作业不允许迟交"
    elif ext not in assignment["allowed_ext"].split(","):
        error = f"文件类型 .{ext} 不在允许范围（{assignment['allowed_ext']}）"
    elif size_mb > assignment["max_size_mb"]:
        error = f"文件大小 {size_mb:.1f} MB 超过上限 {assignment['max_size_mb']} MB"
    elif size_mb == 0:
        error = "文件内容为空"
    else:
        error = None
    if error:
        conn.close()
        flash(error, "err")
        return redirect(url_for("student_assignment", aid=aid))

    latest = conn.execute("SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ?"
                          " ORDER BY version DESC LIMIT 1", (aid, g.user["id"])).fetchone()
    current = conn.execute("SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ?"
                           " AND status = 'active' AND is_current = 1", (aid, g.user["id"])).fetchone()
    version = (latest["version"] + 1) if latest else 1

    ctx = {"class": assignment["class_name"], "code": assignment["class_code"],
           "sid": g.user["login_id"], "name": g.user["name"], "title": assignment["title"],
           "version": version, "date": datetime.now().strftime("%Y%m%d"),
           "time": datetime.now().strftime("%H%M%S"), "ext": ext}
    target_name = storage.render_filename(assignment["naming_rule"], ctx)
    rel_dir = Path(storage.sanitize(assignment["class_code"], 30)) / storage.sanitize(assignment["folder_name"], 60)
    try:
        saved = storage.save_upload(file, rel_dir, target_name)
    except OSError as exc:
        conn.close()
        flash(f"文件保存失败：{exc}", "err")
        return redirect(url_for("student_assignment", aid=aid))

    if current and current["sha256"] == saved["sha256"]:
        (storage.STORAGE_DIR / saved["rel_path"]).unlink(missing_ok=True)
        conn.close()
        flash(f"与已提交文件内容完全一致（回执 {current['receipt_no']}），系统未重复保存", "err")
        return redirect(url_for("student_assignment", aid=aid))

    try:
        if current:
            storage.archive_old_version(current["rel_path"])
            conn.execute("UPDATE submissions SET is_current = 0 WHERE id = ?", (current["id"],))
        receipt = storage.make_receipt()
        conn.execute(
            "INSERT INTO submissions (assignment_id, student_id, version, is_current, original_name, stored_name,"
            " rel_path, size, sha256, status, receipt_no, created_at)"
            " VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (aid, g.user["id"], version, file.filename, saved["stored_name"], saved["rel_path"],
             saved["size"], saved["sha256"], receipt, now()))
        conn.commit()
    except Exception:
        conn.rollback()
        (storage.STORAGE_DIR / saved["rel_path"]).unlink(missing_ok=True)
        conn.close()
        flash("提交失败，请重试；如持续失败请联系教师", "err")
        return redirect(url_for("student_assignment", aid=aid))
    conn.close()
    log("submit_assignment", "assignment", aid,
        f"提交《{assignment['title']}》v{version} → {saved['stored_name']}")
    return redirect(url_for("student_assignment", aid=aid))


@app.get("/student/submission/<int:sid>/download")
@login_required("student")
def student_download(sid):
    conn = connect()
    row = conn.execute("SELECT * FROM submissions WHERE id = ?", (sid,)).fetchone()
    conn.close()
    if not row or row["student_id"] != g.user["id"] or row["status"] != "active":
        abort(404)
    path = storage.STORAGE_DIR / row["rel_path"]
    if not path.exists():
        abort(404)
    log("download_own", "submission", sid, f"下载核对 {row['stored_name']}")
    return send_file(path, as_attachment=True, download_name=row["stored_name"])


@app.post("/student/submission/<int:sid>/delete")
@login_required("student")
def delete_submission(sid):
    conn = connect()
    row = conn.execute("SELECT s.*, a.folder_name, a.title AS assignment_title, c.code AS class_code"
                       " FROM submissions s JOIN assignments a ON a.id = s.assignment_id"
                       " JOIN classes c ON c.id = a.class_id WHERE s.id = ?", (sid,)).fetchone()
    if not row or row["student_id"] != g.user["id"] or row["status"] != "active":
        conn.close()
        abort(404)
    trash_path = storage.move_to_trash(row["rel_path"], row["class_code"], row["folder_name"])
    conn.execute("UPDATE submissions SET status = 'deleted', is_current = 0, deleted_at = ? WHERE id = ?",
                 (now(), sid))
    conn.commit()
    conn.close()
    note = "移入回收目录 " + trash_path if trash_path and trash_path != row["rel_path"] else "文件保留原路径待清理"
    log("delete_submission", "submission", sid,
        f"删除《{row['assignment_title']}》v{row['version']} {row['stored_name']}，{note}")
    flash("作业已删除，可重新提交；本次操作已记入日志", "ok")
    return redirect(url_for("student_assignment", aid=row["assignment_id"]))


@app.route("/account/password", methods=["GET", "POST"])
@login_required()
def change_password():
    if request.method == "POST":
        old = request.form.get("old_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        error = None
        if not g.user["password_hash"] or not check_password_hash(g.user["password_hash"], old):
            error = "当前密码不正确"
        elif pwd_error(new):
            error = pwd_error(new)
        elif new != confirm:
            error = "两次输入的新密码不一致"
        elif new == old:
            error = "新密码不能与当前密码相同"
        if error:
            flash(error, "err")
        else:
            conn = connect()
            conn.execute("UPDATE users SET password_hash = ?, must_set_password = 0 WHERE id = ?",
                         (generate_password_hash(new), g.user["id"]))
            conn.commit()
            conn.close()
            log("change_password", "user", g.user["id"], f"{g.user['login_id']} 修改密码")
            flash("密码已更新，下次登录请使用新密码", "ok")
            return redirect(url_for("teacher_home" if g.user["role"] == "teacher" else "student_home"))
    return render_template("change_password.html")


@app.get("/student/logs")
@login_required("student")
def student_logs():
    conn = connect()
    logs = conn.execute("SELECT l.*, u.name AS actor_name, u.login_id AS actor_login FROM operation_logs l"
                        " LEFT JOIN users u ON u.id = l.actor_id"
                        " WHERE l.actor_id = ? ORDER BY l.id DESC LIMIT 200", (g.user["id"],)).fetchall()
    conn.close()
    return render_template("student/logs.html", logs=logs)


@app.errorhandler(413)
def too_large(_):
    flash("上传文件超过系统限制（100 MB）", "err")
    return redirect(url_for("login"))


@app.errorhandler(403)
def forbidden(_):
    return render_template("error.html", code=403, message="无权访问该页面"), 403


@app.errorhandler(404)
def not_found(_):
    return render_template("error.html", code=404, message="页面或记录不存在"), 404


init_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
