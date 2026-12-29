# Records the executable demo with https://github.com/charmbracelet/vhs
# Run from the repository root, with pytest-pin on PATH:
#   vhs examples/demo/demo.tape
Output demo.gif

Require bash
Require pytest-pin

Set Shell "bash"
Set FontSize 18
Set Width 1240
Set Height 800
Set Padding 20

# Start the script off camera so the GIF opens on the first demo step.
Hide
Type "clear && bash examples/demo/run_demo.sh"
Enter
Show

Sleep 17s
