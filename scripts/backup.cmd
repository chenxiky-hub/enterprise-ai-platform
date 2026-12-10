@echo off
cd /d "D:\project_manage\enterprise-ai-platform"
"D:\project_manage\enterprise-ai-platform\.venv\Scripts\python.exe" "D:\project_manage\enterprise-ai-platform\scripts\backup.py" --keep 14 >> "D:\project_manage\enterprise-ai-platform\logs\backup.log" 2>&1
