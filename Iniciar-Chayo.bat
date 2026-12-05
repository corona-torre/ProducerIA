@echo off
rem Chayo (oido + voz). Se arranca OCULTA con Iniciar-Chayo.vbs: nada se ve en pantalla ni en el stream.
rem Todo lo que imprime va a data\chayo.log. Para apagarla: Detener-Chayo.bat.
rem El modelo local (llm) NO se arranca: ocupa ~8 GB de RAM y congelo el stream.
cd /d C:\Users\coron\sites\ProducerIA
set PYTHONIOENCODING=utf-8
set LOG=data\chayo.log
echo ==== %date% %time% arrancando >> %LOG%
docker compose --profile gemini up -d controller stt gemini >> %LOG% 2>&1
:loop
.venv\Scripts\python.exe -u bridge\audio_bridge.py --volume 0.05 >> %LOG% 2>&1
if exist data\chayo.stop goto end
echo ==== %date% %time% Chayo se cerro; se vuelve a abrir en 5 s >> %LOG%
timeout /t 5 /nobreak >nul
goto loop
:end
del data\chayo.stop
echo ==== %date% %time% detenida >> %LOG%
