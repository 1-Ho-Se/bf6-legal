@echo off
rem Edita jugadas.txt en 3 ventanas a la vez. Cuando acaben las 3, abre recopilar_analizados.bat o recopilar.py --plan
cd /d "%~dp0"
for %%i in (1 2 3) do start "BF6 jugadas %%i/3" cmd /k ".venv\Scripts\python.exe jugadas.py --parte %%i/3"
