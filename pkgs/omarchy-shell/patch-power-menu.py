import pathlib
import sys

out = pathlib.Path(sys.argv[1])

menu_qml_p = out / "shell" / "plugins" / "menu" / "Menu.qml"
if menu_qml_p.is_file():
    mq_txt = menu_qml_p.read_text(encoding="utf-8")
    old_mq = '      script: "current=$(powerprofilesctl get 2>/dev/null); omarchy-powerprofiles-list 2>/dev/null | while read -r p; do [[ -z $p ]] && continue; printf \'%s\\\\t%s\\\\t%s\\\\n\' \\"$p\\" \\"$p\\" \\"$current\\"; done",'
    new_mq = "\n".join([
        '      script: "current=$(omarchy-powerprofiles-list --active-state 2>/dev/null | awk -F\'\\\\t\' \'$2 == \\"1\\" { print $1; exit }\'); omarchy-powerprofiles-list 2>/dev/null | while read -r p; do [[ -z $p ]] && continue; printf \'%s\\\\t%s\\\\t%s\\\\n\' \\"$p\\" \\"$p\\" \\"$current\\"; done",',
        "      volatile: true,",
    ])
    assert old_mq in mq_txt, "menu/Menu.qml power-profiles script not found"
    menu_qml_p.write_text(mq_txt.replace(old_mq, new_mq, 1), encoding="utf-8")
