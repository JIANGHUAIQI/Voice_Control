Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = folder
On Error Resume Next
shell.Run "pythonw.exe """ & folder & "\launcher.pyw""", 0, False
If Err.Number <> 0 Then
    MsgBox "Cannot start Python. Please install Python and add it to PATH.", 16, "Voice Control"
End If
