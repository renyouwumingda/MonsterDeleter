import os
import sys
import winreg

# Context menu entries: (registry key path, pass %1 to the app)
# The desktop-background entry is spectacle-only: it receives no path argument
# so it can never accidentally send a folder (e.g. the current directory) to trash.
MENU_KEY_BASES = [
    (r"Software\Classes\*\shell\SummonMonster", True),
    (r"Software\Classes\Directory\shell\SummonMonster", True),
    (r"Software\Classes\Directory\Background\shell\SummonMonster", False),
]

def add_context_menu():
    try:
        is_frozen = bool(getattr(sys, "frozen", False))
        if is_frozen:
            command_base = f'"{sys.executable}"'
            icon_str = f'"{sys.executable}",0'
        else:
            # Get absolute paths
            python_exe = sys.executable
            if python_exe.lower().endswith("python.exe"):
                pythonw_exe = python_exe[:-10] + "pythonw.exe"
                if os.path.exists(pythonw_exe):
                    python_exe = pythonw_exe

            script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")

            if not os.path.exists(script_path):
                print(f"Error: {script_path} not found.")
                return

            command_base = f'"{python_exe}" "{script_path}"'
            icon_str = "shell32.dll,32"

        for key_path, pass_target in MENU_KEY_BASES:
            command_str = command_base + (' "%1"' if pass_target else '')

            # Create key
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path)
            winreg.SetValue(key, "", winreg.REG_SZ, "召唤大将怪兽摧毁")
            # Add an icon if possible (using shell32.dll trash icon)
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, icon_str)
            winreg.CloseKey(key)

            # Create command subkey
            command_key_path = key_path + r"\command"
            command_key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, command_key_path)
            winreg.SetValue(command_key, "", winreg.REG_SZ, command_str)
            winreg.CloseKey(command_key)

        print("Successfully added context menu entries!")
    except Exception as e:
        print(f"Error adding context menu: {e}")

if __name__ == "__main__":
    add_context_menu()