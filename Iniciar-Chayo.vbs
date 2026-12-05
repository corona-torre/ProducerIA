' Arranca a Chayo sin ninguna ventana (ni en pantalla ni en la barra de tareas).
' Si ya está corriendo, no abre otra.
Set sh = CreateObject("WScript.Shell")
Set wmi = GetObject("winmgmts:")
For Each p In wmi.ExecQuery("SELECT CommandLine FROM Win32_Process WHERE Name='python.exe'")
  If InStr(p.CommandLine, "audio_bridge") > 0 Then WScript.Quit
Next
sh.Run "cmd /c ""C:\Users\coron\sites\ProducerIA\Iniciar-Chayo.bat""", 0, False
