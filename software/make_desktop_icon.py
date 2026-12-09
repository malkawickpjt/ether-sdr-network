"""Put an "Ether" icon on this PC's desktop that opens launcher.py (the window that starts a station).

Run it once per PC, from the Radioconda Prompt, inside this folder:

    python make_desktop_icon.py

The icon starts the launcher the same way the Radioconda Prompt starts Python (radioconda's activate.bat first), so
GNU Radio and the stations find everything they need.  Run it again after moving this folder.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def fail(text):
    print("\nNOT DONE: " + text)
    sys.exit(1)


def main():
    if sys.platform != "win32":
        fail("this makes a Windows shortcut; start launcher.py with 'python launcher.py' here.")
    prefix = sys.prefix
    activate = os.path.join(prefix, "Scripts", "activate.bat")
    pythonw = os.path.join(prefix, "pythonw.exe")
    if not os.path.exists(activate) or not os.path.exists(pythonw):
        fail("run this from the Radioconda Prompt (this Python, %s, is not radioconda's)." % sys.executable)
    try:
        import PyQt5  # noqa: F401  (the launcher window needs it)
    except Exception:
        fail("PyQt5 is missing in this Python (%s)." % sys.executable)
    comspec = os.environ.get("ComSpec", r"C:\Windows\System32\cmd.exe")
    # cmd /c "call <activate> <prefix> & cd /d <here> & start "" <pythonw> launcher.py"   (cmd drops the outer quotes)
    args = '/c "call "%s" "%s" & cd /d "%s" & start "" "%s" launcher.py"' % (activate, prefix, HERE, pythonw)
    icon = os.path.join(HERE, "ether.ico")
    q = lambda s: "'" + s.replace("'", "''") + "'"
    ps = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$desk = [Environment]::GetFolderPath('Desktop')",
        "$path = Join-Path $desk 'Ether.lnk'",
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($path)",
        "$s.TargetPath = " + q(comspec),
        "$s.Arguments = " + q(args),
        "$s.WorkingDirectory = " + q(HERE),
        "$s.IconLocation = " + q(icon + ",0"),
        "$s.WindowStyle = 7",
        "$s.Description = 'Ether - start a station of the SDR network'",
        "$s.Save()",
        "Write-Output $path"])
    fd, script = tempfile.mkstemp(suffix=".ps1")
    with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
        f.write(ps)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                           capture_output=True, text=True, timeout=60)
    finally:
        try:
            os.remove(script)
        except OSError:
            pass
    if r.returncode == 0 and r.stdout.strip():
        print("\nDone: %s" % r.stdout.strip().splitlines()[-1])
        print("Double-click 'Ether' on the desktop to start a station.")
        return
    # fallback: a .bat file on the desktop does the same
    print("The shortcut could not be made (%s)." % (r.stderr.strip().splitlines()[-1] if r.stderr.strip() else
                                                    "PowerShell gave no answer"))
    desk = os.path.join(os.path.expanduser("~"), "Desktop")
    if not os.path.isdir(desk):
        fail("no Desktop folder found; start the launcher with 'python launcher.py' from the Radioconda Prompt.")
    bat = os.path.join(desk, "Ether.bat")
    with open(bat, "w", encoding="mbcs" if sys.platform == "win32" else "utf-8") as f:
        f.write('@echo off\r\ncall "%s" "%s"\r\ncd /d "%s"\r\nstart "" "%s" launcher.py\r\n'
                % (activate, prefix, HERE, pythonw))
    print("\nDone instead: %s (double-click it to start a station)." % bat)


if __name__ == "__main__":
    main()
