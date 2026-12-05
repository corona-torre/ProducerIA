@echo off
rem Apaga a Chayo (la que corre oculta). Los servicios de Docker siguen arriba.
cd /d C:\Users\coron\sites\ProducerIA
echo.> data\chayo.stop
powershell -NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ? CommandLine -match 'audio_bridge' | %% { Stop-Process -Id $_.ProcessId -Force }"
