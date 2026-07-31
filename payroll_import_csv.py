#!/usr/bin/env python3
"""
Payroll GUI — Single file with:
- CSV import (robust), SQLite backend
- Attendance: check-in / check-out
- Salary computed from completed sessions only (hourly_rate derived from Basic)
- Live open session shown but not counted until checkout
- Stable matplotlib pie chart
- Admin panel (search, add, edit, delete, update, performance) — integrated
"""

import os, csv, sqlite3, threading, time, calendar
from datetime import datetime, date, timedelta
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

# matplotlib
try:
    import matplotlib
    matplotlib.use("TkAgg")
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    import matplotlib.pyplot as plt
    HAS_MPL = True
except Exception:
    HAS_MPL = False

DB_PATH = "payroll_dashboard.db"
STANDARD_HOURS_PER_DAY = 8.0
WORKING_DAYS_PER_MONTH = 22
PAYSILP_WAIT_DAYS = 3

# ---------------------------
# SQLite helpers & schema
# ---------------------------
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def normalize_date(date_str):
    if not date_str:
        return None
    date_str = date_str.strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%m-%d-%Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(date_str, fmt).date().isoformat()
        except ValueError:
            continue
    return date_str

def init_db():
    sql = """
    CREATE TABLE IF NOT EXISTS employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        mobile TEXT,
        address TEXT,
        account_last4 TEXT,
        date_of_joining DATE,
        designation TEXT,
        department TEXT,
        password TEXT,
        is_admin INTEGER DEFAULT 0,
        last_salary_date DATE,
        last_seen TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS salary_components (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id TEXT NOT NULL,
        basic REAL NOT NULL DEFAULT 0.0,
        hra_percent REAL DEFAULT 20.0,
        allowances REAL DEFAULT 0.0,
        overtime_rate REAL DEFAULT 0.0,
        bonus REAL DEFAULT 0.0,
        other_earnings REAL DEFAULT 0.0,
        tax_percent REAL DEFAULT 10.0,
        pf_percent REAL DEFAULT 12.0,
        other_deductions REAL DEFAULT 0.0,
        effective_from DATE DEFAULT (date('now')),
        FOREIGN KEY(employee_id) REFERENCES employees(employee_id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id TEXT NOT NULL,
        checkin TIMESTAMP,
        checkout TIMESTAMP,
        date DATE NOT NULL,
        FOREIGN KEY(employee_id) REFERENCES employees(employee_id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS payroll_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        employee_id TEXT NOT NULL,
        year INTEGER NOT NULL,
        month INTEGER NOT NULL,
        gross REAL,
        pf_amount REAL,
        tax_amount REAL,
        other_deductions REAL,
        total_deductions REAL,
        net_pay REAL,
        generated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        finalized INTEGER DEFAULT 0,
        UNIQUE(employee_id, year, month),
        FOREIGN KEY(employee_id) REFERENCES employees(employee_id) ON DELETE CASCADE
    );
    """
    with get_conn() as conn:
        conn.executescript(sql)
        # Migration: add last_month fields if missing
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(employees)")
        cols = [r["name"] for r in cur.fetchall()]
        if "last_month_hours" not in cols:
            try:
                cur.execute("ALTER TABLE employees ADD COLUMN last_month_hours REAL DEFAULT 0.0")
            except Exception:
                pass
        if "last_month_salary" not in cols:
            try:
                cur.execute("ALTER TABLE employees ADD COLUMN last_month_salary REAL DEFAULT 0.0")
            except Exception:
                pass
        # Migration: normalize any existing date_of_joining formats in the DB
        try:
            cur.execute("SELECT id, date_of_joining FROM employees")
            for row in cur.fetchall():
                old_doj = row["date_of_joining"]
                if old_doj:
                    new_doj = normalize_date(old_doj)
                    if new_doj != old_doj:
                        cur.execute("UPDATE employees SET date_of_joining=? WHERE id=?", (new_doj, row["id"]))
        except Exception:
            pass
        conn.commit()

# ---------------------------
# CSV import (robust)
# ---------------------------
CSV_FIELDS = ["employee_id","name","password","mobile","address","account_last4","date_of_joining","designation","department",
              "basic","hra_pct","allowances","overtime_rate","bonus","tax_pct","pf_pct","other_deductions","is_admin",
              "last_month_hours","last_month_salary"]

def import_employees_from_csv(csv_path):
    inserted = 0; updated = 0

    def try_open(path, enc):
        with open(path, "r", encoding=enc, newline="") as f:
            sample = f.read(4096)
        delim = ',' if sample.count(',') >= sample.count(';') else ';'
        f = open(path, "r", encoding=enc, newline="")
        reader = csv.DictReader(f, delimiter=delim)
        fn = reader.fieldnames
        if not fn:
            f.close()
            raise ValueError("CSV appears empty or malformed.")
        fn = [ (h.strip().lstrip('\ufeff').strip('"').strip("'")) if isinstance(h,str) else h for h in fn ]
        reader.fieldnames = fn
        return f, reader

    file_obj = None; reader = None
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            file_obj, reader = try_open(csv_path, enc)
            break
        except Exception:
            file_obj = None; reader = None
    if reader is None:
        raise ValueError("Could not open CSV with utf-8/utf-16/latin-1 encodings.")

    with file_obj:
        required = ["employee_id","name","password","mobile","address","account_last4","date_of_joining","designation","department",
                    "basic","hra_pct","allowances","overtime_rate","bonus","tax_pct","pf_pct","other_deductions","is_admin"]
        headers = [h.strip() for h in reader.fieldnames]
        missing = [c for c in required if c not in headers]
        if missing:
            raise ValueError(f"CSV missing required columns: {missing}")

        conn = get_conn()
        try:
            cur = conn.cursor()
            for r in reader:
                row = {k.strip(): (v.strip() if isinstance(v,str) else v) for k,v in r.items() if k}
                empid = row.get("employee_id")
                if not empid:
                    continue
                def num(x, default=0.0):
                    try:
                        return float(x) if x not in (None, "") else default
                    except:
                        return default
                basic = num(row.get("basic"))
                hra_pct = num(row.get("hra_pct"), 20.0)
                allowances = num(row.get("allowances"))
                overtime_rate = num(row.get("overtime_rate"))
                bonus = num(row.get("bonus"))
                tax_pct = num(row.get("tax_pct"), 10.0)
                pf_pct = num(row.get("pf_pct"), 12.0)
                other_deductions = num(row.get("other_deductions"))
                is_admin = int(float(row.get("is_admin") or 0))
                last_month_hours = num(row.get("last_month_hours"), 0.0)
                last_month_salary = num(row.get("last_month_salary"), 0.0)
                doj = normalize_date(row.get("date_of_joining"))

                cur.execute("SELECT 1 FROM employees WHERE employee_id=?", (empid,))
                if cur.fetchone():
                    cur.execute("""
                        UPDATE employees SET name=?, mobile=?, address=?, account_last4=?, date_of_joining=?, designation=?, department=?, password=?, is_admin=?, last_month_hours=?, last_month_salary=?
                        WHERE employee_id=?
                    """, (row.get("name"), row.get("mobile"), row.get("address"), row.get("account_last4"), doj, row.get("designation"), row.get("department"), row.get("password"), is_admin, last_month_hours, last_month_salary, empid))
                    cur.execute("""
                        INSERT INTO salary_components (employee_id,basic,hra_percent,allowances,overtime_rate,bonus,other_earnings,tax_percent,pf_percent,other_deductions,effective_from)
                        VALUES (?,?,?,?,?,?,?,?,?,?,date('now'))
                    """, (empid, basic, hra_pct, allowances, overtime_rate, bonus, 0.0, tax_pct, pf_pct, other_deductions))
                    updated += 1
                else:
                    cur.execute("""
                        INSERT INTO employees (employee_id,name,mobile,address,account_last4,date_of_joining,designation,department,password,is_admin,last_month_hours,last_month_salary)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (empid, row.get("name"), row.get("mobile"), row.get("address"), row.get("account_last4"), doj, row.get("designation"), row.get("department"), row.get("password"), is_admin, last_month_hours, last_month_salary))
                    cur.execute("""
                        INSERT INTO salary_components (employee_id,basic,hra_percent,allowances,overtime_rate,bonus,other_earnings,tax_percent,pf_percent,other_deductions,effective_from)
                        VALUES (?,?,?,?,?,?,?,?,?,?,date('now'))
                    """, (empid, basic, hra_pct, allowances, overtime_rate, bonus, 0.0, tax_pct, pf_pct, other_deductions))
                    inserted += 1
            conn.commit()
        finally:
            conn.close()
    return inserted, updated

# ---------------------------
# Attendance functions (safe)
# ---------------------------
def record_checkin(empid, ts=None):
    ts = ts or datetime.now(); d = ts.date().isoformat()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO attendance (employee_id, checkin, date) VALUES (?,?,?)", (empid, ts, d))
        cur.execute("UPDATE employees SET last_seen=? WHERE employee_id=?", (ts, empid))
        conn.commit()
        return True

def record_checkout(empid, ts=None):
    """
    Checkout only updates an existing open checkin for today.
    If no open checkin found, do NOT insert a checkout-only row.
    Returns True if updated, False if no open session found.
    """
    ts = ts or datetime.now()
    d = ts.date().isoformat()
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, checkin FROM attendance WHERE employee_id=? AND date=? AND checkout IS NULL ORDER BY id DESC LIMIT 1", (empid, d))
        r = cur.fetchone()
        if r:
            ck = r["checkin"]
            try:
                if ck and isinstance(ck, str):
                    ck_dt = datetime.fromisoformat(ck)
                else:
                    ck_dt = ck
                if ck_dt and ts < ck_dt:
                    ts = ck_dt + timedelta(minutes=1)
            except Exception:
                pass
            cur.execute("UPDATE attendance SET checkout=? WHERE id=?", (ts, r["id"]))
            cur.execute("UPDATE employees SET last_seen=? WHERE employee_id=?", (ts, empid))
            conn.commit()
            return True
        else:
            return False

# ---------------------------
# Hours & payroll calculation (completed sessions only)
# ---------------------------
def money(x): return round(float(x or 0.0), 2)

def _get_salary_component(conn, employee_id):
    cur = conn.cursor()
    cur.execute("SELECT * FROM salary_components WHERE employee_id=? ORDER BY effective_from DESC LIMIT 1", (employee_id,))
    return cur.fetchone()

def _compute_hours_for_period(conn, employee_id, year, month, include_open_sessions=False):
    start = date(year, month, 1)
    end = date(year, month, calendar.monthrange(year, month)[1])
    cur = conn.cursor()
    cur.execute("""
        SELECT checkin, checkout FROM attendance
        WHERE employee_id=? AND date BETWEEN ? AND ?
    """, (employee_id, start.isoformat(), end.isoformat()))
    rows = cur.fetchall()
    total_hours = 0.0
    overtime_hours = 0.0

    for r in rows:
        ci = r["checkin"]; co = r["checkout"]
        if not ci:
            continue
        # skip open rows unless explicitly included
        if co in (None, "") and not include_open_sessions:
            continue
        try:
            # normalize checkin
            if isinstance(ci, str):
                try:
                    ci_dt = datetime.fromisoformat(ci)
                except Exception:
                    ci_dt = datetime.strptime(ci, "%Y-%m-%d %H:%M:%S")
            else:
                ci_dt = ci

            # normalize checkout
            if co in (None, ""):
                co_dt = datetime.now()
            else:
                if isinstance(co, str):
                    try:
                        co_dt = datetime.fromisoformat(co)
                    except Exception:
                        co_dt = datetime.strptime(co, "%Y-%m-%d %H:%M:%S")
                else:
                    co_dt = co

            if not (ci_dt and co_dt) or co_dt < ci_dt:
                continue

            hours = (co_dt - ci_dt).total_seconds() / 3600.0
            total_hours += hours
            if hours > STANDARD_HOURS_PER_DAY:
                overtime_hours += (hours - STANDARD_HOURS_PER_DAY)
        except Exception:
            # ignore malformed row but keep processing others
            continue

    # days_present: number of full 8-hour blocks
    days_present = int(total_hours // STANDARD_HOURS_PER_DAY)
    return {"total_hours": round(total_hours, 2), "overtime_hours": round(overtime_hours, 2), "days_present": days_present}

def calculate_month_salary(employee_id, year=None, month=None):
    today = date.today()
    if year is None: year = today.year
    if month is None: month = today.month
    with get_conn() as conn:
        comp = _get_salary_component(conn, employee_id)
        if not comp:
            # return sensible zero-values rather than raising
            return {
                "year": year, "month": month, "basic": 0.0, "hourly_rate": 0.0,
                "earned_from_hours": 0.0, "hra": 0.0, "allowances": 0.0,
                "overtime_hours": 0.0, "overtime_earnings": 0.0,
                "gross": 0.0, "pf_amount": 0.0, "tax_amount": 0.0,
                "other_deductions": 0.0, "total_deductions": 0.0, "net_pay": 0.0,
                "days_present": 0, "total_hours": 0.0, "monthly_hours": WORKING_DAYS_PER_MONTH * STANDARD_HOURS_PER_DAY,
                "extra_hours_beyond_month": 0.0
            }

        basic = comp["basic"] or 0.0
        hra_pct = comp["hra_percent"] or 0.0
        allowances = comp["allowances"] or 0.0
        overtime_rate = comp["overtime_rate"] or 0.0
        bonus = comp["bonus"] or 0.0
        other = comp["other_earnings"] or 0.0
        tax_pct = comp["tax_percent"] or 0.0
        pf_pct = comp["pf_percent"] or 0.0
        other_deductions = comp["other_deductions"] or 0.0

        hours_info = _compute_hours_for_period(conn, employee_id, year, month, include_open_sessions=False)
        total_hours = hours_info["total_hours"]
        overtime_hours = hours_info["overtime_hours"]
        days_present = hours_info["days_present"]

        monthly_hours = WORKING_DAYS_PER_MONTH * STANDARD_HOURS_PER_DAY
        hourly_rate = (basic / monthly_hours) if monthly_hours > 0 else 0.0

        earnings_hours = hourly_rate * total_hours
        hra_amount = (hra_pct / 100.0) * earnings_hours
        prorated_allowances = (allowances / monthly_hours) * total_hours if monthly_hours > 0 else 0.0

        # extra beyond monthly target
        extra_hours_beyond_month = max(0.0, total_hours - monthly_hours)
        extra_earn_beyond_month = extra_hours_beyond_month * hourly_rate

        overtime_earnings = (overtime_hours * overtime_rate) + extra_earn_beyond_month

        gross = earnings_hours + hra_amount + prorated_allowances + bonus + other + overtime_earnings

        pf_amount = (pf_pct / 100.0) * earnings_hours
        taxable = max(0.0, gross - pf_amount)
        tax_amount = (tax_pct / 100.0) * taxable

        total_deductions = pf_amount + tax_amount + other_deductions
        net_pay = gross - total_deductions

        return {
            "year": year, "month": month,
            "basic": money(basic),
            "hourly_rate": round(hourly_rate, 2),
            "earned_from_hours": money(earnings_hours),
            "hra": money(hra_amount), "allowances": money(prorated_allowances),
            "overtime_hours": round(overtime_hours + extra_hours_beyond_month, 2),
            "overtime_earnings": money(overtime_earnings),
            "gross": money(gross), "pf_amount": money(pf_amount), "tax_amount": money(tax_amount),
            "other_deductions": money(other_deductions), "total_deductions": money(total_deductions), "net_pay": money(net_pay),
            "days_present": days_present, "total_hours": total_hours,
            "monthly_hours": monthly_hours, "extra_hours_beyond_month": round(extra_hours_beyond_month, 2)
        }

def generate_due_payslips():
    cutoff = date.today() - timedelta(days=PAYSILP_WAIT_DAYS)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT DISTINCT employee_id, strftime('%Y', date) as y, strftime('%m', date) as m
            FROM attendance
            WHERE date(date, 'start of month', '+1 month', '-1 day') <= ?
        """, (cutoff.isoformat(),))
        combos = cur.fetchall()
        for c in combos:
            emp = c["employee_id"]; year = int(c["y"]); month = int(c["m"])
            cur.execute("SELECT finalized FROM payroll_records WHERE employee_id=? AND year=? AND month=?", (emp, year, month))
            row = cur.fetchone()
            if row and row["finalized"]==1:
                continue
            sal = calculate_month_salary(emp, year, month)
            if row:
                cur.execute("""
                    UPDATE payroll_records SET gross=?, pf_amount=?, tax_amount=?, other_deductions=?, total_deductions=?, net_pay=?, generated_at=CURRENT_TIMESTAMP, finalized=1
                    WHERE employee_id=? AND year=? AND month=?
                """, (sal["gross"], sal["pf_amount"], sal["tax_amount"], sal["other_deductions"], sal["total_deductions"], sal["net_pay"], emp, year, month))
            else:
                cur.execute("""
                    INSERT INTO payroll_records (employee_id, year, month, gross, pf_amount, tax_amount, other_deductions, total_deductions, net_pay, finalized)
                    VALUES (?,?,?,?,?,?,?,?,?,1)
                """, (emp, year, month, sal["gross"], sal["pf_amount"], sal["tax_amount"], sal["other_deductions"], sal["total_deductions"], sal["net_pay"]))
        conn.commit()

def get_open_session_hours(employee_id):
    with get_conn() as conn:
        cur = conn.cursor()
        today = date.today().isoformat()
        cur.execute("SELECT id, checkin FROM attendance WHERE employee_id=? AND date=? AND checkout IS NULL ORDER BY id DESC LIMIT 1", (employee_id, today))
        r = cur.fetchone()
        if not r or not r["checkin"]:
            return 0.0, None
        try:
            ci = r["checkin"]
            if isinstance(ci, str):
                try:
                    ci_dt = datetime.fromisoformat(ci)
                except Exception:
                    ci_dt = datetime.strptime(ci, "%Y-%m-%d %H:%M:%S")
            else:
                ci_dt = ci
            now = datetime.now()
            hours = round((now - ci_dt).total_seconds()/3600.0, 2) if now > ci_dt else 0.0
            return hours, ci_dt
        except Exception:
            return 0.0, None

# ---------------------------
# GUI
# ---------------------------
class PayrollApp:
    def __init__(self, root):
        self.root = root
        root.title("Payroll Calculator — Hours-based")
        root.geometry("1020x700")
        self.current_emp = None
        self.stop_live = threading.Event()
        self.chart_canvas = None
        self._last_chart_key = None
        self._build_login()
        generate_due_payslips()

    def _build_login(self):
        # Build a login screen with both Employee and Admin login sections
        for w in self.root.winfo_children(): w.destroy()
        frm = ttk.Frame(self.root, padding=18); frm.pack(fill=tk.BOTH, expand=True)

        # Left: Employee login
        left = ttk.Frame(frm); left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0,20))
        ttk.Label(left, text="Employee Login", font=("Segoe UI", 16, "bold")).pack(anchor=tk.W)
        ttk.Label(left, text="Enter your Employee ID and password.", wraplength=420).pack(anchor=tk.W, pady=(4,8))
        form = ttk.Frame(left); form.pack(anchor=tk.W, pady=(10,0))
        ttk.Label(form, text="Employee ID:").grid(row=0,column=0, pady=6, sticky=tk.W)
        self.e_empid = ttk.Entry(form, width=30); self.e_empid.grid(row=0,column=1)
        ttk.Label(form, text="Password:").grid(row=1,column=0, pady=6, sticky=tk.W)
        self.e_pwd = ttk.Entry(form, width=30, show="*"); self.e_pwd.grid(row=1,column=1)
        ttk.Button(form, text="Login", command=self.handle_login).grid(row=2,column=0,columnspan=2, pady=10, sticky="ew")
        ttk.Button(left, text="Import employees from CSV", command=self.prompt_import_csv).pack(anchor=tk.W, pady=(12,0))

        # Right: Admin login (separate)
        admin_box = ttk.Frame(frm); admin_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ttk.Label(admin_box, text="Admin Login", font=("Segoe UI", 16, "bold")).pack(anchor=tk.W)
        ttk.Label(admin_box, text="HR / Admin credentials", wraplength=420).pack(anchor=tk.W, pady=(4,8))
        aform = ttk.Frame(admin_box); aform.pack(anchor=tk.W, pady=(10,0))
        ttk.Label(aform, text="Admin ID:").grid(row=0,column=0, pady=6, sticky=tk.W)
        self.a_empid = ttk.Entry(aform, width=30); self.a_empid.grid(row=0,column=1)
        ttk.Label(aform, text="Password:").grid(row=1,column=0, pady=6, sticky=tk.W)
        self.a_pwd = ttk.Entry(aform, width=30, show="*"); self.a_pwd.grid(row=1,column=1)
        ttk.Button(aform, text="Admin Login", command=self.handle_admin_login).grid(row=2,column=0,columnspan=2, pady=10, sticky="ew")

        # Note: CSV template removed per your request

    def prompt_import_csv(self):
        path = filedialog.askopenfilename(title="Select employees CSV", filetypes=[("CSV files","*.csv"),("All files","*.*")])
        if not path: return
        try:
            inserted, updated = import_employees_from_csv(path)
            messagebox.showinfo("Import complete", f"Inserted: {inserted}  Updated: {updated}")
        except Exception as e:
            messagebox.showerror("Import error", str(e))

    def handle_login(self):
        empid = self.e_empid.get().strip(); pwd = self.e_pwd.get().strip()
        if not empid or not pwd:
            messagebox.showwarning("Input", "Enter both ID and password.")
            return
        with get_conn() as conn:
            cur = conn.cursor(); cur.execute("SELECT * FROM employees WHERE employee_id=?", (empid,))
            row = cur.fetchone()
            if not row: messagebox.showerror("Login failed", "Employee not found"); return
            if (row["password"] or "") != pwd:
                messagebox.showerror("Login failed", "Incorrect password"); return
            ts = datetime.now(); cur.execute("UPDATE employees SET last_seen=? WHERE employee_id=?", (ts, empid)); conn.commit()
            self.current_emp = dict(row); self.current_emp["last_seen"] = ts
        # regular employee dashboard
        self.build_dashboard()

    def handle_admin_login(self):
        empid = self.a_empid.get().strip(); pwd = self.a_pwd.get().strip()
        if not empid or not pwd:
            messagebox.showwarning("Input", "Enter Admin ID and password.")
            return
        with get_conn() as conn:
            cur = conn.cursor(); cur.execute("SELECT * FROM employees WHERE employee_id=?", (empid,))
            row = cur.fetchone()
            if not row:
                messagebox.showerror("Login failed", "Admin not found"); return
            if int(row["is_admin"] or 0) != 1:
                messagebox.showerror("Login failed", "This account is not marked as admin"); return
            if (row["password"] or "") != pwd:
                messagebox.showerror("Login failed", "Incorrect password"); return
            ts = datetime.now(); cur.execute("UPDATE employees SET last_seen=? WHERE employee_id=?", (ts, empid)); conn.commit()
            self.current_emp = dict(row); self.current_emp["last_seen"] = ts
        self.build_admin_panel()

    # ---------------------------
    # Employee dashboard (unchanged)
    # ---------------------------
    def build_dashboard(self):
        for w in self.root.winfo_children(): w.destroy()
        topbar = ttk.Frame(self.root, padding=6); topbar.pack(fill=tk.X)
        ttk.Label(topbar, text=f"{self.current_emp['name']}  •  {self.current_emp['employee_id']}", font=("Segoe UI",10,"bold")).pack(side=tk.LEFT)
        ttk.Button(topbar, text="Logout", command=self.logout).pack(side=tk.RIGHT)
        main = ttk.Frame(self.root, padding=10); main.pack(fill=tk.BOTH, expand=True)
        left = ttk.Frame(main); left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0,10))
        right = ttk.Frame(main, width=420); right.pack(side=tk.LEFT, fill=tk.Y)

        card = ttk.LabelFrame(left, text="Employee Info", padding=8); card.pack(fill=tk.X)
        lines = [
            f"Name: {self.current_emp['name']}",
            f"Employee ID: {self.current_emp['employee_id']}",
            f"Mobile: {self.current_emp.get('mobile') or '—'}",
            f"Address: {self.current_emp.get('address') or '—'}",
            f"Account (last4): {self.current_emp.get('account_last4') or '—'}",
            f"Date of joining: {self.current_emp.get('date_of_joining') or '—'}",
            f"Designation: {self.current_emp.get('designation') or '—'}",
            f"Department: {self.current_emp.get('department') or '—'}",
        ]
        for t in lines: ttk.Label(card, text=t).pack(anchor=tk.W)

        att_card = ttk.LabelFrame(left, text="Attendance", padding=8); att_card.pack(fill=tk.X, pady=(10,0))
        btnf = ttk.Frame(att_card); btnf.pack(fill=tk.X)
        ttk.Button(btnf, text="Entry (Check-in)", command=self.do_checkin).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        ttk.Button(btnf, text="Exit (Check-out)", command=self.do_checkout).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        self.lbl_att_status = ttk.Label(att_card, text="Last action: —"); self.lbl_att_status.pack(anchor=tk.W, pady=(6,0))

        summary_card = ttk.LabelFrame(left, text="Attendance Summary (This Month)", padding=8); summary_card.pack(fill=tk.BOTH, pady=(10,0))
        self.lbl_days = ttk.Label(summary_card, text="Days present: —"); self.lbl_days.pack(anchor=tk.W)
        self.lbl_hours = ttk.Label(summary_card, text="Total hours: —"); self.lbl_hours.pack(anchor=tk.W)
        self.lbl_overtime = ttk.Label(summary_card, text="Overtime hours: —"); self.lbl_overtime.pack(anchor=tk.W)

        salary_card = ttk.LabelFrame(left, text="Salary Summary (This Month)", padding=8); salary_card.pack(fill=tk.BOTH, pady=(10,0))
        self.lbl_hourly = ttk.Label(salary_card, text="Hourly rate: —"); self.lbl_hourly.pack(anchor=tk.W)
        self.lbl_earned = ttk.Label(salary_card, text="Earned from hours: —"); self.lbl_earned.pack(anchor=tk.W)
        self.lbl_basic = ttk.Label(salary_card, text="Basic (monthly): —"); self.lbl_basic.pack(anchor=tk.W)
        self.lbl_gross = ttk.Label(salary_card, text="Gross: —"); self.lbl_gross.pack(anchor=tk.W)
        self.lbl_deductions = ttk.Label(salary_card, text="Total Deductions: —"); self.lbl_deductions.pack(anchor=tk.W)
        self.lbl_net = ttk.Label(salary_card, text="Net Pay: —", font=("Segoe UI", 10, "bold")); self.lbl_net.pack(anchor=tk.W)
        self.lbl_prev = ttk.Label(salary_card, text="Prev month: hours — , net — "); self.lbl_prev.pack(anchor=tk.W, pady=(6,0))

        action_bar = ttk.Frame(left); action_bar.pack(fill=tk.X, pady=(8,0))
        ttk.Button(action_bar, text="Download Payslip (CSV)", command=self.download_payslip).pack(side=tk.LEFT, padx=4)
        ttk.Button(action_bar, text="Compare Prev Month (recalc)", command=self.compare_prev).pack(side=tk.LEFT, padx=4)

        chart_card = ttk.LabelFrame(right, text="Worked Hours Chart", padding=8); chart_card.pack(fill=tk.BOTH, expand=True)
        self.chart_container = ttk.Frame(chart_card); self.chart_container.pack(fill=tk.BOTH, expand=True)
        log_card = ttk.LabelFrame(right, text="Activity Log", padding=8); log_card.pack(fill=tk.BOTH, expand=False, pady=(8,0))
        self.txt_log = tk.Text(log_card, height=12, wrap=tk.WORD, state=tk.DISABLED); self.txt_log.pack(fill=tk.BOTH)

        self.stop_live.clear()
        self.refresh_dashboard(initial=True)
        self.root.after(2000, self._live_updater_tick)

    def _live_updater_tick(self):
        if not self.stop_live.is_set() and self.current_emp:
            try:
                self.refresh_dashboard()
            except Exception:
                pass
            self.root.after(2000, self._live_updater_tick)

    def refresh_dashboard(self, initial=False):
        empid = self.current_emp["employee_id"]
        try:
            generate_due_payslips()
        except Exception as e:
            self._log(f"generate_due_payslips() error: {e}")

        today = date.today()
        try:
            sal = calculate_month_salary(empid, today.year, today.month)
        except Exception as e:
            self._log(f"calculate_month_salary() error for current month: {e}")
            sal = {"total_hours": 0.0, "net_pay": 0.0, "monthly_hours": WORKING_DAYS_PER_MONTH * STANDARD_HOURS_PER_DAY, "overtime_hours": 0.0, "gross": 0.0, "hourly_rate": 0.0, "earned_from_hours": 0.0, "basic": 0.0, "total_deductions": 0.0}

        # Prev month prefer payroll_records (finalized), fallback to employees.last_month_salary
        prev_sal = None
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT year,month,net_pay FROM payroll_records WHERE employee_id=? AND finalized=1 ORDER BY year DESC, month DESC LIMIT 1", (empid,))
            prow = cur.fetchone()
            if prow:
                try:
                    prev_sal = calculate_month_salary(empid, int(prow["year"]), int(prow["month"]))
                except Exception:
                    prev_sal = {"total_hours": 0.0, "net_pay": prow["net_pay"] or 0.0}
            else:
                cur.execute("SELECT last_month_hours,last_month_salary FROM employees WHERE employee_id=?", (empid,))
                er = cur.fetchone()
                if er:
                    prev_sal = {"total_hours": er["last_month_hours"] or 0.0, "net_pay": er["last_month_salary"] or 0.0}

        if prev_sal is None:
            prev_sal = {"total_hours":0.0, "net_pay":0.0}

        self.lbl_days.config(text=f"Days present: {sal.get('days_present',0)}")
        self.lbl_hours.config(text=f"Total hours: {sal.get('total_hours',0.0)} hrs")
        self.lbl_overtime.config(text=f"Overtime hours: {sal.get('overtime_hours',0.0)} hrs")
        self.lbl_hourly.config(text=f"Hourly rate: ₹ {sal.get('hourly_rate',0.0)}")
        self.lbl_earned.config(text=f"Earned from hours: ₹ {sal.get('earned_from_hours',0.0)}")
        self.lbl_basic.config(text=f"Basic: ₹ {sal.get('basic',0.0)}")
        self.lbl_gross.config(text=f"Gross: ₹ {sal.get('gross',0.0)}")
        self.lbl_deductions.config(text=f"Total Deductions: ₹ {sal.get('total_deductions',0.0)}")
        self.lbl_net.config(text=f"Net Pay: ₹ {sal.get('net_pay',0.0)}")
        self.lbl_prev.config(text=f"Prev month: hours {prev_sal.get('total_hours',0.0)} hrs , net ₹ {prev_sal.get('net_pay',0.0)}")

        # show open (live) session hours separately (not included in salary)
        open_hours, open_ci = get_open_session_hours(empid)
        if open_ci:
            try:
                s = open_ci.strftime('%H:%M:%S')
            except Exception:
                s = str(open_ci)
            self.lbl_att_status.config(text=f"Current session: started {s} • {open_hours} hrs (not added to salary until checkout)")
        else:
            self.lbl_att_status.config(text="Last action: —")

        last_seen = self.current_emp.get("last_seen") or "—"
        self._log(f"Refreshed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  Last seen: {last_seen}")

        # Pie slices based on fixed monthly target
        monthly_hours = sal.get("monthly_hours", WORKING_DAYS_PER_MONTH * STANDARD_HOURS_PER_DAY)
        current_hours = min(sal.get("total_hours", 0.0), monthly_hours)
        overtime_hours = max(0.0, sal.get("total_hours",0.0) - monthly_hours)
        remaining = max(0.0, monthly_hours - sal.get("total_hours",0.0))

        chart_key = (round(current_hours,2), round(overtime_hours,2), round(remaining,2))
        if chart_key != self._last_chart_key:
            # call a robust _draw_chart expected below
            try:
                self._draw_chart(current_hours, overtime_hours, remaining, monthly_hours)
            except Exception as e:
                self._log(f"_draw_chart error: {e}")
            self._last_chart_key = chart_key

    def _draw_chart(self, current_hours, overtime_hours, remaining_hours, monthly_hours=None):
        # clear existing widgets
        for w in self.chart_container.winfo_children():
            try:
                w.destroy()
            except Exception:
                pass

        if HAS_MPL:
            fig, ax = plt.subplots(figsize=(5,4), dpi=90)
            labels=[]; sizes=[]; colors=[]
            if current_hours > 0:
                labels.append("Completed"); sizes.append(current_hours); colors.append('#4CAF50')  # green
            if overtime_hours > 0:
                labels.append("Overtime"); sizes.append(overtime_hours); colors.append('#FF7043')  # orange
            if remaining_hours > 0:
                labels.append("Remaining"); sizes.append(remaining_hours); colors.append('#C0C0C0')  # grey
            if not sizes:
                labels = ["No hours"]; sizes = [1]; colors = ['#E0E0E0']

            def autopct_func(pct):
                return f"{pct:.1f}%"

            wedges, texts, autotexts = ax.pie(sizes, labels=labels, autopct=autopct_func, startangle=90, colors=colors, wedgeprops=dict(edgecolor='white'))
            ax.axis('equal'); ax.set_title("Work distribution (hrs)")
            if monthly_hours:
                txt = f"{current_hours:.2f} / {monthly_hours:.0f} hrs"
                ax.text(0, -0.1, txt, ha='center', va='center', fontsize=10)

            # always create new canvas
            try:
                canvas = FigureCanvasTkAgg(fig, master=self.chart_container)
                canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
                canvas.draw()
                self.chart_canvas = canvas
            except Exception:
                ttk.Label(self.chart_container, text=f"Worked: {current_hours + overtime_hours} hrs\nCurrent: {current_hours} hrs\nOvertime: {overtime_hours} hrs\nRemaining: {remaining_hours} hrs").pack(anchor=tk.NW)
            finally:
                plt.close(fig)
        else:
            ttk.Label(self.chart_container, text=f"Worked: {current_hours + overtime_hours} hrs\nCurrent: {current_hours} hrs\nOvertime: {overtime_hours} hrs\nRemaining: {remaining_hours} hrs").pack(anchor=tk.NW)

    def _log(self, msg):
        self.txt_log.configure(state=tk.NORMAL)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.txt_log.insert(tk.END, f"[{ts}] {msg}\n"); self.txt_log.see(tk.END); self.txt_log.configure(state=tk.DISABLED)

    def do_checkin(self):
        empid = self.current_emp["employee_id"]
        record_checkin(empid)
        self._log(f"Check-in recorded at {datetime.now().strftime('%H:%M:%S')}")
        with get_conn() as conn:
            cur = conn.cursor(); cur.execute("SELECT last_seen FROM employees WHERE employee_id=?", (empid,)); r = cur.fetchone()
            if r: self.current_emp["last_seen"] = r["last_seen"]
        self.refresh_dashboard()

    def do_checkout(self):
        empid = self.current_emp["employee_id"]
        ok = record_checkout(empid)
        if not ok:
            messagebox.showwarning("No open session", "No active check-in found for today. Please press Entry first before checkout.")
            return
        self._log(f"Check-out recorded at {datetime.now().strftime('%H:%M:%S')}")
        with get_conn() as conn:
            cur = conn.cursor(); cur.execute("SELECT last_seen FROM employees WHERE employee_id=?", (empid,)); r = cur.fetchone()
            if r: self.current_emp["last_seen"] = r["last_seen"]
        self.refresh_dashboard()

    def download_payslip(self):
        empid = self.current_emp["employee_id"]
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT year,month FROM payroll_records WHERE employee_id=? AND finalized=1 ORDER BY year DESC, month DESC LIMIT 1", (empid,))
            row = cur.fetchone()
            if not row:
                sal = calculate_month_salary(empid, date.today().year, date.today().month)
                year, month = date.today().year, date.today().month
            else:
                year, month = row["year"], row["month"]
                sal = calculate_month_salary(empid, year, month)
        default_name = f"payslip_{empid}_{year}_{month:02d}.csv"
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=default_name, filetypes=[("CSV","*.csv"),("All files","*.*")])
        if not path: return
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Employee ID", empid]); w.writerow(["Name", self.current_emp["name"]]); w.writerow([])
                w.writerow(["Year", year]); w.writerow(["Month", month]); w.writerow([])
                w.writerow(["Hourly rate", sal["hourly_rate"]]); w.writerow(["Total hours", sal["total_hours"]])
                w.writerow(["Earned from hours", sal["earned_from_hours"]]); w.writerow(["HRA", sal["hra"]]); w.writerow(["Allowances", sal["allowances"]])
                w.writerow(["Overtime hours", sal["overtime_hours"]]); w.writerow(["Overtime earnings", sal["overtime_earnings"]])
                w.writerow(["Gross", sal["gross"]]); w.writerow([]); w.writerow(["PF", sal["pf_amount"]]); w.writerow(["Tax", sal["tax_amount"]])
                w.writerow(["Other deductions", sal["other_deductions"]]); w.writerow(["Total deductions", sal["total_deductions"]]); w.writerow(["Net pay", sal["net_pay"]])
            messagebox.showinfo("Saved", f"Payslip saved to:\n{path}"); self._log(f"Payslip downloaded: {os.path.basename(path)}")
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def compare_prev(self):
        empid = self.current_emp["employee_id"]; today = date.today()
        cur = calculate_month_salary(empid, today.year, today.month)
        prevdate = today.replace(day=1) - timedelta(days=1)
        prev = None
        # prefer payroll record, else fallback to last_month_salary in employees table
        with get_conn() as conn:
            curc = conn.cursor()
            curc.execute("SELECT year,month,net_pay FROM payroll_records WHERE employee_id=? AND finalized=1 ORDER BY year DESC, month DESC LIMIT 1", (empid,))
            prow = curc.fetchone()
            if prow:
                try:
                    prev = calculate_month_salary(empid, int(prow["year"]), int(prow["month"]))
                except Exception:
                    prev = {"total_hours": 0.0, "gross": 0.0, "net_pay": prow["net_pay"] or 0.0}
            else:
                curc.execute("SELECT last_month_hours,last_month_salary FROM employees WHERE employee_id=?", (empid,))
                er = curc.fetchone()
                if er:
                    prev = {"total_hours": er["last_month_hours"] or 0.0, "gross": 0.0, "net_pay": er["last_month_salary"] or 0.0}
        if prev is None:
            prev = {"total_hours":0.0, "net_pay":0.0}
        messagebox.showinfo("Comparison", f"This month - Hours {cur['total_hours']} | Gross {cur['gross']} | Net {cur['net_pay']}\nPrev month - Hours {prev['total_hours']} | Gross {prev.get('gross',0.0)} | Net {prev['net_pay']}")

    def logout(self):
        self.stop_live.set()
        self.current_emp = None
        self._build_login()

    # ---------------------------
    # Admin panel (NEW & improved)
    # ---------------------------
    def build_admin_panel(self):
        for w in self.root.winfo_children(): w.destroy()
        topbar = ttk.Frame(self.root, padding=6); topbar.pack(fill=tk.X)
        ttk.Label(topbar, text=f"Admin: {self.current_emp['name']}  •  {self.current_emp['employee_id']}", font=("Segoe UI",10,"bold")).pack(side=tk.LEFT)
        ttk.Button(topbar, text="Logout", command=self.logout).pack(side=tk.RIGHT)
        main = ttk.Frame(self.root, padding=8); main.pack(fill=tk.BOTH, expand=True)
        left = ttk.Frame(main); left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0,8))
        right = ttk.Frame(main, width=380); right.pack(side=tk.LEFT, fill=tk.Y)

        # Search + controls on top
        ctrl = ttk.Frame(left); ctrl.pack(fill=tk.X, pady=(0,8))
        ttk.Label(ctrl, text="Search:").pack(side=tk.LEFT)
        self.admin_search_var = tk.StringVar()
        se = ttk.Entry(ctrl, textvariable=self.admin_search_var, width=36); se.pack(side=tk.LEFT, padx=(6,6))
        se.bind("<Return>", lambda e: self.admin_refresh_list())
        ttk.Button(ctrl, text="Search", command=self.admin_refresh_list).pack(side=tk.LEFT)
        ttk.Button(ctrl, text="Refresh", command=self.admin_refresh_list).pack(side=tk.LEFT, padx=(6,0))
        ttk.Button(ctrl, text="Add Employee", command=self.admin_add_employee_dialog).pack(side=tk.LEFT, padx=(6,0))

        # Treeview list
        cols = ("employee_id","name","designation","department","mobile","is_admin","last_seen")
        self.admin_tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        for c in cols:
            self.admin_tree.heading(c, text=c.replace("_"," ").title())
            self.admin_tree.column(c, width=120 if c=="name" else 90, anchor=tk.W)
        self.admin_tree.pack(fill=tk.BOTH, expand=True)
        # Bind selection to update details/performance (fixed)
        self.admin_tree.bind("<<TreeviewSelect>>", lambda e: self._on_admin_tree_select())
        self.admin_tree.bind("<Double-1>", lambda e: self.admin_edit_selected())

        # bottom action buttons: Edit / Update / Delete
        bottomf = ttk.Frame(left); bottomf.pack(fill=tk.X, pady=(6,0))
        ttk.Button(bottomf, text="Edit Selected", command=self.admin_edit_selected).pack(side=tk.LEFT)
        ttk.Button(bottomf, text="Update Selected", command=self.admin_edit_selected).pack(side=tk.LEFT, padx=(6,0))  # same dialog used to update
        ttk.Button(bottomf, text="Delete Selected", command=self.admin_delete_selected).pack(side=tk.LEFT, padx=(6,0))

        # Right side - employee details + performance
        details = ttk.LabelFrame(right, text="Employee Details", padding=8); details.pack(fill=tk.X)
        self.admin_detail_text = tk.Text(details, height=10, wrap=tk.WORD, state=tk.DISABLED)
        self.admin_detail_text.pack(fill=tk.BOTH)

        perf = ttk.LabelFrame(right, text="Performance (Hours & Pay)", padding=8); perf.pack(fill=tk.X, pady=(8,0))
        self.admin_perf_label = ttk.Label(perf, text="Select an employee to view performance", wraplength=340, justify=tk.LEFT)
        self.admin_perf_label.pack(anchor=tk.W)

        # initial load
        self.admin_refresh_list()

    def admin_refresh_list(self):
        q = self.admin_search_var.get().strip() if hasattr(self, "admin_search_var") else ""
        with get_conn() as conn:
            cur = conn.cursor()
            if q:
                like = f"%{q}%"
                cur.execute("SELECT employee_id,name,designation,department,mobile,is_admin,last_seen FROM employees WHERE employee_id LIKE ? OR name LIKE ? OR designation LIKE ? OR department LIKE ? ORDER BY name", (like,like,like,like))
            else:
                cur.execute("SELECT employee_id,name,designation,department,mobile,is_admin,last_seen FROM employees ORDER BY name")
            rows = cur.fetchall()
        # clear tree
        for i in self.admin_tree.get_children():
            self.admin_tree.delete(i)
        for r in rows:
            vals = (r["employee_id"], r["name"], r["designation"] or "", r["department"] or "", r["mobile"] or "", "Yes" if int(r["is_admin"] or 0)==1 else "No", r["last_seen"] or "")
            self.admin_tree.insert("", tk.END, iid=r["employee_id"], values=vals)
        # clear detail
        self._admin_clear_detail()

    def _admin_clear_detail(self):
        self.admin_detail_text.configure(state=tk.NORMAL); self.admin_detail_text.delete("1.0", tk.END); self.admin_detail_text.configure(state=tk.DISABLED)
        self.admin_perf_label.config(text="Select an employee to view performance")

    def admin_get_selected(self):
        sel = self.admin_tree.selection()
        if not sel: return None
        return sel[0]

    def _on_admin_tree_select(self):
        empid = self.admin_get_selected()
        if not empid:
            self._admin_clear_detail(); return
        # Show details & performance for selected item
        self._admin_show_details_and_perf(empid)

    def admin_edit_selected(self):
        empid = self.admin_get_selected()
        if not empid:
            messagebox.showwarning("Select", "Please select an employee from the list.")
            return
        self.admin_edit_employee_dialog(empid)

    def admin_delete_selected(self):
        empid = self.admin_get_selected()
        if not empid:
            messagebox.showwarning("Select", "Please select an employee from the list.")
            return
        if not messagebox.askyesno("Confirm", f"Delete employee {empid}? This will remove attendance and payroll records as well."):
            return
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM employees WHERE employee_id=?", (empid,))
            conn.commit()
        # also update employees.csv if exists (rewrite without deleted row)
        csv_path = os.path.join(os.getcwd(), "employees.csv")
        if os.path.exists(csv_path):
            try:
                rows = []
                with open(csv_path, "r", newline="", encoding="utf-8") as f:
                    r = csv.DictReader(f)
                    hdr = r.fieldnames or CSV_FIELDS
                    for rr in r:
                        if rr.get("employee_id") != empid:
                            rows.append(rr)
                with open(csv_path, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(CSV_FIELDS)
                    for rr in rows:
                        w.writerow([rr.get(h,"") for h in CSV_FIELDS])
            except Exception:
                pass

        self.admin_refresh_list()
        messagebox.showinfo("Deleted", f"{empid} removed.")

    def admin_add_employee_dialog(self):
        dlg = tk.Toplevel(self.root); dlg.title("Add Employee"); dlg.transient(self.root); dlg.grab_set()
        frm = ttk.Frame(dlg, padding=8); frm.pack(fill=tk.BOTH, expand=True)
        labels = ["Employee ID","Name","Password","Mobile","Address","Account last4","Date of joining (YYYY-MM-DD)","Designation","Department","Is Admin (0/1)"]
        entries = {}
        for i,L in enumerate(labels):
            ttk.Label(frm, text=L).grid(row=i, column=0, sticky=tk.W, pady=4)
            e = ttk.Entry(frm, width=40); e.grid(row=i, column=1, pady=4)
            entries[L] = e
        # salary components
        salary_labels = ["Basic","HRA %","Allowances","Overtime rate","Bonus","Tax %","PF %","Other deductions"]
        salary_entries = {}
        base_row = len(labels)+1
        for j,L in enumerate(salary_labels):
            ttk.Label(frm, text=L).grid(row=base_row+j, column=0, sticky=tk.W, pady=4)
            e = ttk.Entry(frm, width=20); e.grid(row=base_row+j, column=1, pady=4, sticky=tk.W)
            salary_entries[L] = e

        def do_add():
            empid = entries["Employee ID"].get().strip()
            name = entries["Name"].get().strip()
            pwd = entries["Password"].get().strip()
            if not empid or not name:
                messagebox.showwarning("Input", "Employee ID and Name required.")
                return
            try:
                is_admin = int(entries["Is Admin (0/1)"].get().strip() or 0)
                if is_admin not in (0, 1):
                    raise ValueError()
            except ValueError:
                messagebox.showwarning("Input", "Is Admin must be 0 or 1.")
                return

            doj = entries["Date of joining (YYYY-MM-DD)"].get().strip()
            if doj:
                doj_norm = normalize_date(doj)
                try:
                    datetime.fromisoformat(doj_norm)
                    doj = doj_norm
                except ValueError:
                    messagebox.showwarning("Input", "Invalid date format for Date of Joining. Please use YYYY-MM-DD.")
                    return
            else:
                doj = None

            with get_conn() as conn:
                cur = conn.cursor()
                try:
                    cur.execute("INSERT INTO employees (employee_id,name,password,mobile,address,account_last4,date_of_joining,designation,department,is_admin,last_month_hours,last_month_salary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                (empid, name, pwd, entries["Mobile"].get().strip(), entries["Address"].get().strip(), entries["Account last4"].get().strip(), doj, entries["Designation"].get().strip(), entries["Department"].get().strip(), is_admin, 0.0, 0.0))
                except sqlite3.IntegrityError as ex:
                    messagebox.showerror("Error", f"Could not add employee: {ex}")
                    return
                # insert salary components
                def n(x, d=0.0):
                    try: return float(x) if x not in (None,"") else d
                    except: return d
                cur.execute("INSERT INTO salary_components (employee_id,basic,hra_percent,allowances,overtime_rate,bonus,tax_percent,pf_percent,other_deductions,effective_from) VALUES (?,?,?,?,?,?,?,?,?,date('now'))",
                            (empid, n(salary_entries["Basic"].get()), n(salary_entries["HRA %"].get(),20.0), n(salary_entries["Allowances"].get()), n(salary_entries["Overtime rate"].get()), n(salary_entries["Bonus"].get()), n(salary_entries["Tax %"].get(),10.0), n(salary_entries["PF %"].get(),12.0), n(salary_entries["Other deductions"].get()),))
                conn.commit()
            # update employees.csv (append or create with headers)
            csv_path = os.path.join(os.getcwd(), "employees.csv")
            write_header = not os.path.exists(csv_path)
            try:
                with open(csv_path, "a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if write_header:
                        w.writerow(CSV_FIELDS)
                    rowvals = {
                        "employee_id": empid,
                        "name": name,
                        "password": pwd,
                        "mobile": entries["Mobile"].get().strip(),
                        "address": entries["Address"].get().strip(),
                        "account_last4": entries["Account last4"].get().strip(),
                        "date_of_joining": doj or "",
                        "designation": entries["Designation"].get().strip(),
                        "department": entries["Department"].get().strip(),
                        "basic": salary_entries["Basic"].get().strip() or "0",
                        "hra_pct": salary_entries["HRA %"].get().strip() or "20",
                        "allowances": salary_entries["Allowances"].get().strip() or "0",
                        "overtime_rate": salary_entries["Overtime rate"].get().strip() or "0",
                        "bonus": salary_entries["Bonus"].get().strip() or "0",
                        "tax_pct": salary_entries["Tax %"].get().strip() or "10",
                        "pf_pct": salary_entries["PF %"].get().strip() or "12",
                        "other_deductions": salary_entries["Other deductions"].get().strip() or "0",
                        "is_admin": str(is_admin),
                        "last_month_hours": "0",
                        "last_month_salary": "0"
                    }
                    w.writerow([rowvals.get(h,"") for h in CSV_FIELDS])
            except Exception as e:
                messagebox.showwarning("CSV write", f"Employee added to DB but failed to append employees.csv: {e}")
            dlg.destroy()
            self.admin_refresh_list()
            messagebox.showinfo("Added", f"Employee {empid} added.")

        ttk.Button(frm, text="Add Employee", command=do_add).grid(row=base_row+len(salary_labels), column=0, columnspan=2, pady=10)

    def admin_edit_employee_dialog(self, employee_id):
        # load current details
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM employees WHERE employee_id=?", (employee_id,))
            emp = cur.fetchone()
            comp = _get_salary_component(conn, employee_id)
        if not emp:
            messagebox.showerror("Not found", "Employee not found.")
            return
        dlg = tk.Toplevel(self.root); dlg.title(f"Edit {employee_id}"); dlg.transient(self.root); dlg.grab_set()
        frm = ttk.Frame(dlg, padding=8); frm.pack(fill=tk.BOTH, expand=True)
        fields = [("Name", emp["name"]), ("Password", emp["password"] or ""), ("Mobile", emp["mobile"] or ""), ("Address", emp["address"] or ""), ("Account last4", emp["account_last4"] or ""), ("Date of joining (YYYY-MM-DD)", emp["date_of_joining"] or ""), ("Designation", emp["designation"] or ""), ("Department", emp["department"] or ""), ("Is Admin (0/1)", str(int(emp["is_admin"] or 0)))]
        entries = {}
        for i,(lbl, val) in enumerate(fields):
            ttk.Label(frm, text=lbl).grid(row=i, column=0, sticky=tk.W, pady=4)
            e = ttk.Entry(frm, width=40); e.grid(row=i, column=1, pady=4)
            e.insert(0, val)
            entries[lbl] = e
        # salary components edit
        sc_vals = {
            "Basic": (comp["basic"] if comp else 0.0),
            "HRA %": (comp["hra_percent"] if comp else 20.0),
            "Allowances": (comp["allowances"] if comp else 0.0),
            "Overtime rate": (comp["overtime_rate"] if comp else 0.0),
            "Bonus": (comp["bonus"] if comp else 0.0),
            "Tax %": (comp["tax_percent"] if comp else 10.0),
            "PF %": (comp["pf_percent"] if comp else 12.0),
            "Other deductions": (comp["other_deductions"] if comp else 0.0)
        }
        base = len(fields)+1
        sall = {}
        for j,(k,v) in enumerate(sc_vals.items()):
            ttk.Label(frm, text=k).grid(row=base+j, column=0, sticky=tk.W, pady=4)
            e = ttk.Entry(frm, width=20); e.grid(row=base+j, column=1, pady=4, sticky=tk.W)
            e.insert(0, str(v))
            sall[k] = e

        def do_save():
            name = entries["Name"].get().strip()
            if not name:
                messagebox.showwarning("Input", "Name required.")
                return
            try:
                is_admin = int(entries["Is Admin (0/1)"].get().strip() or 0)
                if is_admin not in (0, 1):
                    raise ValueError()
            except ValueError:
                messagebox.showwarning("Input", "Is Admin must be 0 or 1.")
                return

            doj = entries["Date of joining (YYYY-MM-DD)"].get().strip()
            if doj:
                doj_norm = normalize_date(doj)
                try:
                    datetime.fromisoformat(doj_norm)
                    doj = doj_norm
                except ValueError:
                    messagebox.showwarning("Input", "Invalid date format for Date of Joining. Please use YYYY-MM-DD.")
                    return
            else:
                doj = None

            with get_conn() as conn:
                cur = conn.cursor()
                cur.execute("UPDATE employees SET name=?, password=?, mobile=?, address=?, account_last4=?, date_of_joining=?, designation=?, department=?, is_admin=? WHERE employee_id=?",
                            (entries["Name"].get().strip(), entries["Password"].get().strip(), entries["Mobile"].get().strip(), entries["Address"].get().strip(), entries["Account last4"].get().strip(), doj, entries["Designation"].get().strip(), entries["Department"].get().strip(), is_admin, employee_id))
                # insert a new salary_components row (effective now) to update
                def tofloat(x, d=0.0):
                    try: return float(x)
                    except: return d
                cur.execute("INSERT INTO salary_components (employee_id,basic,hra_percent,allowances,overtime_rate,bonus,other_earnings,tax_percent,pf_percent,other_deductions,effective_from) VALUES (?,?,?,?,?,?,?,?,?,?,date('now'))",
                            (employee_id, tofloat(sall["Basic"].get(),0.0), tofloat(sall["HRA %"].get(),20.0), tofloat(sall["Allowances"].get(),0.0), tofloat(sall["Overtime rate"].get(),0.0), tofloat(sall["Bonus"].get(),0.0), 0.0, tofloat(sall["Tax %"].get(),10.0), tofloat(sall["PF %"].get(),12.0), tofloat(sall["Other deductions"].get(),0.0)))
                conn.commit()
            # Update employees.csv if present (replace row matching employee_id)
            csv_path = os.path.join(os.getcwd(), "employees.csv")
            if os.path.exists(csv_path):
                try:
                    rows_out = []
                    with open(csv_path, "r", newline="", encoding="utf-8") as f:
                        reader = csv.DictReader(f)
                        hdr = reader.fieldnames or CSV_FIELDS
                        for rr in reader:
                            if rr.get("employee_id") == employee_id:
                                rr["name"] = entries["Name"].get().strip()
                                rr["password"] = entries["Password"].get().strip()
                                rr["mobile"] = entries["Mobile"].get().strip()
                                rr["address"] = entries["Address"].get().strip()
                                rr["account_last4"] = entries["Account last4"].get().strip()
                                rr["date_of_joining"] = doj or ""
                                rr["designation"] = entries["Designation"].get().strip()
                                rr["department"] = entries["Department"].get().strip()
                                rr["is_admin"] = str(is_admin)
                                rr["basic"] = sall["Basic"].get().strip()
                                rr["hra_pct"] = sall["HRA %"].get().strip()
                                rr["allowances"] = sall["Allowances"].get().strip()
                                rr["overtime_rate"] = sall["Overtime rate"].get().strip()
                                rr["bonus"] = sall["Bonus"].get().strip()
                                rr["tax_pct"] = sall["Tax %"].get().strip()
                                rr["pf_pct"] = sall["PF %"].get().strip()
                                rr["other_deductions"] = sall["Other deductions"].get().strip()
                            rows_out.append(rr)
                    with open(csv_path, "w", newline="", encoding="utf-8") as f:
                        w = csv.writer(f)
                        w.writerow(CSV_FIELDS)
                        for rrr in rows_out:
                            w.writerow([rrr.get(h,"") for h in CSV_FIELDS])
                except Exception as e:
                    messagebox.showwarning("CSV update", f"Saved to DB but failed to update employees.csv: {e}")

            dlg.destroy()
            self.admin_refresh_list()
            messagebox.showinfo("Saved", "Employee updated and salary components recorded.")
            # refresh details & performance for this employee
            self._admin_show_details_and_perf(employee_id)

        ttk.Button(frm, text="Save changes", command=do_save).grid(row=base+len(sc_vals), column=0, columnspan=2, pady=10)

        # show details & performance when we open edit dialog
        self._admin_show_details_and_perf(employee_id)

    def _admin_show_details_and_perf(self, employee_id):
        # fetch basic info and recent performance
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM employees WHERE employee_id=?", (employee_id,))
            emp = cur.fetchone()
        if not emp:
            self._admin_clear_detail(); return
        text = []
        text.append(f"Name: {emp['name']}")
        text.append(f"Employee ID: {emp['employee_id']}")
        text.append(f"Mobile: {emp['mobile'] or '—'}")
        text.append(f"Designation: {emp['designation'] or '—'}")
        text.append(f"Department: {emp['department'] or '—'}")
        text.append(f"Date of joining: {emp['date_of_joining'] or '—'}")
        self.admin_detail_text.configure(state=tk.NORMAL); self.admin_detail_text.delete("1.0", tk.END); self.admin_detail_text.insert(tk.END, "\n".join(text)); self.admin_detail_text.configure(state=tk.DISABLED)

        # performance: this month and prev month (handle missing salary components gracefully)
        today = date.today()
        try:
            cur_sal = calculate_month_salary(employee_id, today.year, today.month)
        except Exception as e:
            cur_sal = None
        prev_date = today.replace(day=1) - timedelta(days=1)
        prev_sal = None
        # prefer finalized payroll record; otherwise fallback to employees.last_month_salary
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT year,month,net_pay FROM payroll_records WHERE employee_id=? AND finalized=1 ORDER BY year DESC, month DESC LIMIT 1", (employee_id,))
            prow = cur.fetchone()
            if prow:
                try:
                    prev_sal = calculate_month_salary(employee_id, int(prow["year"]), int(prow["month"]))
                except Exception:
                    prev_sal = {"total_hours": 0.0, "gross": 0.0, "net_pay": prow["net_pay"] or 0.0}
            else:
                cur.execute("SELECT last_month_hours,last_month_salary FROM employees WHERE employee_id=?", (employee_id,))
                er = cur.fetchone()
                if er:
                    prev_sal = {"total_hours": er["last_month_hours"] or 0.0, "net_pay": er["last_month_salary"] or 0.0}
        if cur_sal is None:
            perf = "This month: salary components missing or calculation error"
        else:
            perf = f"This month: Hours {cur_sal['total_hours']} | Net ₹ {cur_sal['net_pay']}"
        if prev_sal is None:
            perf += "\nPrev month: no payroll record and no last_month data"
        else:
            perf += f"\nPrev month: Hours {prev_sal.get('total_hours',0.0)} | Net ₹ {prev_sal.get('net_pay',0.0)}"
        # include basic hourly and gross for admin quick glance if available
        if cur_sal:
            perf += f"\nHourly rate: ₹{cur_sal['hourly_rate']} | Gross: ₹{cur_sal['gross']}"
        self.admin_perf_label.config(text=perf)

# ---------------------------
# Run
# ---------------------------
def main():
    init_db()
    root = tk.Tk()
    app = PayrollApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()

