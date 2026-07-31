# Hours-Based Payroll Management System

A robust, modern desktop application built using Python, Tkinter, and SQLite to manage employee attendance and automate hours-based salary computations.

## 🚀 Features

- **Robust CSV Import**: Seamlessly import or update employee profiles, database credentials, and basic salary structure details from standard CSV spreadsheets.
- **SQLite Database Backend**: Self-maintaining schema with automatic database migrations and date-format normalization.
- **Interactive Attendance Logging**: Clean, simple check-in and check-out system tracking live hours worked per session.
- **Dynamic Salary Calculation**:
  - Automatically derives hourly rates based on the monthly Basic salary.
  - Automatically handles HRA, allowances, PF, and income taxes.
  - Tracks and calculates daily overtime (hours worked beyond the standard 8 hours/day) and monthly overtime (overall hours worked beyond the monthly target).
- **Auto-Generating Payslips**: Runs finalizations after standard wait periods (`PAYSILP_WAIT_DAYS`) pass and offers payslip downloads as CSV documents.
- **Live Matplotlib Metrics**: Beautiful, real-time pie charts displaying completed, overtime, and remaining hours worked dynamically updated on the dashboard.
- **Administrative Panel**: Secured HR dashboard to search, add, edit, update performance details, and delete employees.

---

## 🛠️ Tech Stack & Requirements

- **Python**: Version 3.12+ (supports Python 3.14)
- **Database**: SQLite3
- **GUI Framework**: Tkinter / ttk
- **Data Visualization**: Matplotlib (optional fallback to text widgets if not installed)

---

## 📁 File Structure

- `payroll_import_csv.py`: The core monolithic python script containing the SQLite connection, business logic, calculation engines, and GUI interfaces.
- `employees.csv`: Template spreadsheet containing sample employee dataset.
- `payroll_dashboard.db`: Generated SQLite database file containing structured tables for employees, attendance history, salary rules, and finalized payroll archives.

---

## 🏃 Getting Started

### 1. Installation
Clone or navigate to the directory and install dependencies:
```bash
pip install matplotlib
```

### 2. Launch the Application
Run the script using python:
```bash
python payroll_import_csv.py
```

### 3. Log In
- **Admin Login**:
  - Employee ID: `EMP001`
  - Password: `sachin@123`
- **Employee Login**:
  - Employee ID: `EMP002`
  - Password: `arpit@123`
