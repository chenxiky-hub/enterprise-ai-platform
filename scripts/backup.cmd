@echo off
cd /d "D:\project_manage\enterprise-agent-platform"
"D:\project_manage\enterprise-agent-platform\.venv\Scripts\python.exe" "D:\project_manage\enterprise-agent-platform\scripts\backup.py" --keep 14 >> "D:\project_manage\enterprise-agent-platform\logs\backup.log" 2>&1
