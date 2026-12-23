# Guide to read before use

What to know before inspecting or building in TouchDesigner with `td.py`. `python3 td.py help` lists the commands. `python3 td.py guide WORD` prints only the section whose heading contains WORD.

## Workflow

1. Connect. `td.py status` lists the TDs that respond. With none, launch one with `td.py open FILE.toe`. With several, set `TOUCHDESIGNER_BRIDGE_TO` to a pid or part of the .toe name.
2. Look. `ls`, `flow`, `op` and `err` show the current shape. `par` returns only non-default parameters. `find / --expr WORD` and `--text WORD` find the OPs whose expressions or DAT text contain a word.
3. Look up an unfamiliar OP before building with it: `types '*particle*'` finds the type, `parinfo PATH` gives parameter names and menu values, `doc TYPE` explains it. Do not guess parameter names.
4. Build. `build` creates and wires several OPs at once: one line per OP (`name type par=value ...`), then one line per wire (`a -> b`, `a -> b[1]`). `set PATH name=value` sets values; `name==expr` sets an expression, in `build` lines too (no spaces inside the expression there).
5. Verify. `err` for errors, `cook` for load, `top` for the image, `geo` for point counts, `chop` for values. Always look at the image: it can be all white or all black with no errors. `new`, `build`, `set` and `wire` list the errors and warnings of what they touched as `E` and `W` lines: read them. An error is not done, and a warning is not noise: clear each one, or say in the report which stay and why. A command that answers with a refusal or exits non-zero did not happen.

What no command does, do with `py`.

- `td.py py 'result = ...'` runs Python inside TD and prints `result`. A longer script goes in through standard input: `td.py py - < script.py`.
- The script sees what the textport sees (`op`, `root`, `absTime`, `project`, `tdu`).
- Paths on the command line are converted for TD. Paths written inside a script are not: under WSL, write them as TD sees them (`D:/work/file.glsl`).
- OPs a script makes with `create()` all start on one spot. After the script, those that lie on another are arranged as `build` arranges what it makes, and the reply lists each OP that moved, from where to where. Wire them in the script, so they are arranged along the wiring. When the script sets every position itself, run it with `py --no-arrange` (or put `arrange = False` in it) and nothing is moved.
- `py` does not take `--when`. Put `td.py wait --when 'EXPR'` before it.
- A wrong path or parameter name is answered with the near names that exist. Read the reply before retrying.
- Commands add a `note` line when what they just did has a known catch: a type made by `new` or `build` that needs a setting, a picture from `top` that is black, white all over or holds invalid values. The note is advice at the moment it applies, so it is not repeated in this guide.
- Each changing command is one undo step, and `undo` takes it back.

In a project someone has open, only inspect. Change things only when asked, or in a project you opened yourself. Do not save, except a project you opened yourself when the file is what was asked for: `td.py py 'result = project.save()'`.

## Leave a network a person can work with

Someone will open the network after you and change it by hand. This section is about what you build yourself.

- Name each OP with its own word and what it is for: `noise_drift`, `blur_glow`, `out_final`. What leaves a COMP is an Out operator (`outTOP`, `outCHOP`, `outDAT`, `outPOP`), in `/project1` as in any other: the final picture of a project is an Out TOP, not a Null. Do not rename what is already there unless asked. Not `noise1`, and not a bare `drift` or `out`: the name is read in expressions, lists and errors, where nothing else says what kind of node it is, and a Null named `out` reads as an Out operator. In a network that already has a naming style, follow that style.
- Say why it is there. In `build`, text after `#` on a line becomes the node's comment; `note PATH 'text'` sets it later.
- Put the values worth changing on the parent COMP: `knob /project1 Speed=1.6@sim/inst.vec0valuey` adds a custom parameter on a Controls page and drives the target from it.
- Give a stage its own COMP when it has more than a handful of nodes.
- Arrange along the wiring with `layout COMP` (`--deep` for every COMP below). A chain runs along one row, further inputs come in from below, an OP that another names in a parameter is placed as if wired into it (an LFO just left of what reads it, the camera and geometry leading into the Render TOP), a material sits right under its Geometry COMP, and OPs nothing refers to go in columns to the right. `build` into an empty COMP arranges by itself. Make a material in the same `build` as the Geometry COMP that uses it, with `material=NAME` on that line: a reference set afterwards with `set` moves nothing, so the two can end up apart.
- When a COMP holds several stages and a title on each would help, a box can go around one: `box /project1 '2 Lighting' light smooth compose --body 'what this stage does'`. This is optional. `layout` keeps OPs in their boxes.
- Look at the network the way its owner will: `shot COMP` saves a picture of the TD window with that COMP framed in the network editor. Coordinates do not show a wire that crosses the picture or a node far from the rest.
- Run `overlaps` after building by script. It lists OPs lying on top of each other and wires that run right to left. A wire should not have to turn back: move the OP, or wire in the order the picture flows.
- In shaders, comment each uniform with what its components mean, and each step with what it does to the picture.
- Remove what is not used. A GLSL TOP or POP creates default DATs next to itself; delete them once it points at your own.

In a network a person arranged, leave the positions, names, comments and boxes as they are unless asked.

- Adding to it: wire in the same `build` that creates (`grade -> glow`, with `grade` already there). The new OPs go beside what they are wired to. Put into an existing wire (`grade -> glow`, `glow -> final`), they sit on that wire: when there is no room, `final` and everything right of it moves over as one piece, and the reply says so. Nothing else moves.
- `layout` refuses a COMP that holds OPs it did not place. When asked to tidy the network, `layout COMP --yes`: chains keep their top-to-bottom order, boxes keep their OPs, the network stays where it was, and `undo` takes it back. In a network you built, `layout` also arranges again what someone nudged since, and names it.

## Operators or code

How much goes into operators and how much into a shader or a script decides who can change the network afterwards. When the user says which they want (everything in one optimised shader, or every step as a node), do that. Otherwise:

- A step someone will want to watch or adjust on its own is an operator: its viewer shows the result and its parameters are the controls.
- Steps that only mean something together (the terms of one formula, per-pixel maths that would take a row of Math and Level operators) are one shader or script. A row of operators nobody will touch one by one is harder to read than ten lines of code.
- Where load matters, code wins: each operator in a chain costs per cook (see Load and memory). Say so when you merge operators for speed.
- One shader or script does one job that has a name. Its numbers are uniforms or custom parameters (`knob`), not constants in the code, so they can be changed without reading it.
- Python is for what happens on an event. A value that follows another value is an expression on the parameter, where it can be seen.

## How TD behaves

Cooking

- An OP cooks only when something asks for its output. With no viewer and no output, `cook` returns 0 and particles stay at 0. Open the viewer of the output TOP to run it: `td.py py 'op("/project1/out_final").openViewer()'`.
- A change to a material, a uniform of a GLSL MAT or the render flag inside a Geometry COMP reaches the Render TOP on the next frame, not in the frame it is made. A script that changes one and reads `numpyArray()` right away gets the old picture. `compare` and `measure` cook every TOP the picture is made from first, sources first, so they see it at once; in a script, `cook(force=True)` the Render TOP and then each TOP after it, or read on a later frame.
- OPs made by `new` and `build` have their node viewer on, and each viewer costs cook time. Turn them off when the network gets heavy: `flag '/project1/*' viewer=0`.
- OPs in the location open in the network editor cook for their viewers, so the result of `cook` changes with that location.
- Delayed execution (`run(..., delayFrames=1)`) stops while the timeline is paused unless it is given `delayRef=op.TDResources`.

Building

- The minimum that renders in 3D is a Geometry COMP (render and display flags on the last OP inside), a Camera COMP and a Render TOP. A light is needed only for materials that use lighting.
- Shaders go in through `write`. The DAT is marked as GLSL, docked to the OP that compiles it and compiled at once; the reply says `compiled` or lists the compiler's errors. `rename` keeps the OP pointing at a renamed shader DAT.
- A `py` script is one undo step. If it raises part-way, what it changed is undone, so a failed script does not leave the network half-built. Not covered are files, Python state (`storage`, `sys`, module variables) and what callbacks did, at once or in later frames. A script that moves controls to test them puts them back itself, in `try` / `finally`.
- When a script rebuilds a COMP by deleting and making it again, keep out of that COMP what has to outlive it: the Window COMP on the output, a connection to a device, a process started with `subprocess`. Point the window at a Null outside, and lock that Null (`flag PATH lock=1`) while rebuilding, so the last picture stays up. Custom parameter values start over with the COMP: read them first and set them again.
- In a `py` script a relative `op('name')` finds nothing, because the script does not run inside a COMP. Get the COMP first: `p = op('/project1'); p.op('name')`.
- A GLSL TOP reads three inputs. For more, use a GLSL Multi TOP; `err` names a GLSL TOP wired with more. `setInputs` takes OPs only; an output of a COMP (`comp.outputConnectors[n]`) goes in through `inputConnectors[i].connect(...)`.
- GLSL MATs that share uniforms keep the values in one MAT, and the others point at it with `inherit`. Kept apart, one is left with old values and a change seems to do nothing. Uniforms and arrays added to that MAT after `inherit` is set are passed on too (checked on 2025.33230). An array passed on this way still leaves the warning `Uniform '...' is not assigned` on the MAT that inherits it, although the shader receives the values; setting the same array on that MAT as well clears the warning.
- A parameter that names an OP reads a plain name as a place next to the OP that has the parameter, and `./name` as a place inside it. On a Container COMP, `top = out_final` is its sibling and `top = ./out_final` its child. `..` alone is the parent of that OP, but `../name` is read from one level above: on `/project1/c`, `../out_final` looks for `/out_final`. For a sibling, write the bare name.
- A TOP to POP puts its first TOP into `Color` while First RGBA Contains (`rgba`) is Color, its default, whatever Attribute Scope says. Set `rgba=custom` and the names in Attribute Scope become attributes with the values of the channels in Channel Scope (`input0chanscope=r input0attrscope=Heat`). Do not add the same name under New Attribute as well: the attribute is then made by New Attribute and stays at 0.
- An expression on a material that reads the result of the Render TOP drawing it (`op('render').height`, a camera's `worldTransform`) makes a cook loop, which `err` shows. Read the settings instead (`op('render').par.resolutionh`, the camera's own parameters).
- A Table DAT is written one cell at a time (`t[row, col] = v`); a slice raises Cell does not exist.
- `set` adds sequence blocks as needed (`attr3func=lt` on an OP that has two blocks).
- A material with a normal map needs tangents on the geometry: an Attribute Create SOP with Compute Tangents, or a Normal POP.

Keys and Perform mode

- A Keyboard In DAT calls `onKey(dat, keyInfo)` in its callbacks DAT. Use `keyInfo.webCode` (`KeyM`, `Digit1`, `ArrowLeft`, `Space`), which does not change with the keyboard language, and act only when `keyInfo.state` is true. In the network editor some keys also act on the network (Tab opens the OP menu), so a show runs in Perform mode (F1).
- Perform mode shows the Window COMP named by `project.performWindowPath`, `/perform` by default, which a new project may not have. Make a Window COMP whose Window Operator is the final Out TOP and set `project.performWindowPath` to it; `err` on the project says when the window it names is missing or shows nothing.

POPs and instancing

- Instancing draws every point of the instance POP. Hiding with the Active attribute or scaling to zero still pays for the point; remove it with a Delete POP.
- Read POP bounds with `bounds()`. `computeBounds()` returned 0.

## Load and memory

- `fps` gives the frame rate and the heaviest OPs in three lines, for a check after every change. When the rate drops, `cook PATH` has the detail.
- An OP keeps the times of its last cook after it stops cooking, and its first cook includes compiling. `cook` and `fps` count only OPs that cook during the measurement; a script that adds up `gpuCookTime` itself has to skip those whose `cookAbsFrame` is old.
- A chain of POPs costs CPU time per operator per cook, almost regardless of the point count. The cost is the number of operators that cook every frame.
- Anything that reads a value that changes every frame (a camera position, `absTime.seconds`) recooks everything after it. Build once what can be built once. Write a changing value into a parameter from an Execute DAT only when its rounded value changes.
- `mem PATH` before making a point set larger. A POP holds about its point capacity times its attribute count, and an operator after a Delete POP keeps the capacity of what went in. Drop attributes first: a Math Mix POP that copies the few attributes still needed onto themselves, with Delete Input Attributes on, passes only those.
- TD's main thread uses a full CPU core even with a light patch, because it spins while waiting for the next frame. That is not load.
- When fps is low but `cook` is light, look outside the patch: a CPU or GPU clock that has dropped, or the refresh rate of the monitor that vsync follows.
- GPU times are a rough guide. Time spent waiting for the GPU can show up as CPU time.
- Every request runs on TD's main thread. One `top` of a full-HD image, or one shot of `motion`, takes most of a frame at 60 fps. A `py` script that takes a second stops the picture for a second.

## Checking the image

- `top PATH` saves a PNG and returns the path. It shrinks by a whole factor and averages each block, so points and thin lines survive. Alpha is dropped, giving the image over black.
- For detail, cut a region instead of saving the frame larger: `top PATH --max 0 --crop 800,400,320,180` (x, y, width, height from the top left) saves every pixel of it. `pix` gives the colour of one point.
- `look PATH` describes the picture in numbers: tonal percentiles, the share that is black, mid, bright or clipped, hues, brightness by thirds, invalid values. Use it to check a claim such as "the mid-tones are lifted" before spending an image on it.
- `nan PATH` finds values that are not finite, and the OP where they start. Run it when part of a picture goes black, or when particles or a feedback loop disappear and do not come back: TD reports no error for such a value. A shader that reads its own last result keeps one for good, so mend the source, then reset the loop; in the shader, replace a state that fails `isnan` or `isinf` with a fresh one. The points of a POP or SOP are read a part per frame, so a million of them take a second or two.
- A very small number can turn into Infinity in a CHOP: `1.5e-323` appended to a Script CHOP came out as Infinity (checked on 2025.33230). A value that decays by a factor each frame gets there in the end. Set it to 0 once it is below about `1e-6`.
- `compare TOP TARGET par=value` (or `--swap 'OLD' --with 'NEW'` for the text of a DAT) answers "did this change do anything, and where". It reads the TOP, makes the change, reads again in the same frame and puts the change back. In a moving scene, two pictures taken at different times cannot answer that. Before each reading it cooks every TOP the picture is made from, and a change that has not shown yet is held for three frames, so `NO VISIBLE DIFFERENCE` means the change does nothing to that picture. A change that shows only after a frame or more is reported as such; in each of those frames A is read again with the change taken back, so a picture that moves on its own does not count as a difference. Feedback, Cache and movie TOPs are not cooked again, since each extra cook would move them a step on; the reply names them.
- `measure PATH` gives numbers to check a picture against: per channel the mean, the smallest and the largest value, and how many pixels go over each level of `--above` (`--above 0.5,0.9,1`), at full resolution and after a fresh cook. `--crop` measures one region. Use it in place of a `numpyArray()` script.
- A still shows the frame in which it was taken. `--when 'EXPR'` holds a command inside TD and runs it in the first frame in which the Python expression is true: `top /project1/out_final --when 'absTime.seconds % 38 > 9'`. A `sleep` in the shell misses the moment by a round trip or more. If the expression is still false after `--wait` seconds (60 by default) the command is refused. Every command except `py` takes it.
- `wait --when 'EXPR'` only waits. Use it to hold a shell script until the project reaches a state.
- `sheet PATH 'EXPR' 'EXPR' ...` takes one shot at each moment, in the order given, each in the first frame its expression is true, and puts them on one numbered sheet with the frame and time of each. `sheet PATH --every 2 --count 12` takes twelve shots two seconds apart. Use it to look through a whole run of a piece.
- Several commands started in the background with the same `--when` all run in the same frame. That captures every stage of a chain at one moment.
- With the working colour space at pass-through (the default), TOP values are stored and shown as they are. To work in linear light, keep the chain in a float format (`rgba16float`), do blurs, glow and lens effects there, and convert to display values once, in the last shader.
- `top`, `motion`, `compare`, `sheet`, `panel`, `record` and `perform` take `--file PATH`. Without it they save under the temp folder, which is emptied only after that TD has gone.
- `info` names the license. Under a Non-Commercial license every TOP is held to 1280x1280: a larger one is scaled down, which changes blurs, glows and anything measured in pixels, and `err` lists each TOP it scaled with the size it asked for. H.264 and H.265 recording need a Commercial license.

## Checking a panel

- `panel COMP` saves a picture of a panel COMP as TD draws it: a floating viewer of the panel's own size is opened, taken and closed. A Parameter COMP shows its values there, which an OP Viewer TOP does not. In Perform mode the picture is of the Perform window.
- `click COMP --u 0.5 --v 0.5` presses and releases the left mouse button on a panel COMP, `u` and `v` from its bottom left, as a person would: Panel Execute DATs and a Button's own callbacks run. The reply names the panel that took the click, the panel values that changed and any error a callback raised. `--frames N` holds the button down for N frames, `--right` uses the right button. A panel takes a click only where TD draws it; one drawn nowhere (no Perform window, no viewer) is drawn in a floating viewer for the click, which is closed after, and the reply says so. Values read before, while held down and after, so a momentary button reads `state 0 -> 1 -> 0`.

## Checking movement

- `motion PATH` takes several frames and reports how much of the picture changes per step, how fast it flows, whether it rushes outward, pans or rolls, and how even the speed is. It saves the frames as one sheet. Keep `--every` at 1 to 3 for speed and direction; a larger step is only for the sheet.
- On the whole frame a small object is a few pixels. `--crop X,Y,W,H` takes the shots from one region at full size.
- `--follow 'EXPR'` keeps a moving object in the middle of every shot. The expression returns its pixel (x, y from the top left) at each shot; `--size` sets the side of the square (240 by default). The report says where the pixel went and when it left the picture. This finds an object that flips over or passes through another.
- The pixel of a scene point comes from the camera. With horizontal field of view `fov`, picture `W`×`H` and `k = (W / 2) / tan(fov / 2)`, a point `q` in camera space lands at `(W / 2 - k * q.x / q.z, H / 2 + k * q.y / q.z)`:

```bash
Q="op('/project1/cam').worldTransform.getInverse() * tdu.Position(*op('/project1/geo/out1').points('P')[9])"
python3 td.py motion /project1/out_final --every 4 --size 240 \
  --follow "(lambda q: (960 - 1144.1 * q.x / q.z, 540 + 1144.1 * q.y / q.z))($Q)" \
  --when "(lambda q: q.z < 0 and abs(q.x / q.z) < 0.5 and abs(q.y / q.z) < 0.25)($Q)"
```

  Here `k` is 1144.1 (1920 wide, `fov` 80). The `--when` starts the shots once the point is in front of the camera and inside the frame.
- `trace PATH PAR ... frames=300` follows parameters frame by frame: range, top speed, the hardest jolt, reversals per second, and the shape as a strip of characters. A few reversals a second is natural for a hand-held or vehicle camera; tens is jitter, often a stepped lookup table.
- `record PATH --seconds 3 --file clip.mp4` writes a movie, in MPEG-4 where H.264 needs a license that is missing. A sheet does not show what happens between two shots or the pace of the motion; a movie does. Extract its frames and compare neighbours to find the one frame that jumps.
- `perform TOP --f score.txt --file clip.mp4` plays a list of timed changes and records it: the way to film a piece that is played by hand, or to see one change with everything else the same. The README has the format. Put `keep COMP` in the score when it calls functions that move the COMP's parameters, and undo what else they change in lines after `end`. Particles and feedback start from where they are, so two runs differ in detail unless the score resets them.
- `record` and `perform` take the sound of a CHOP with `--audio PATH`. For checking the picture against the sound, write a .mov: MP3 in an .mp4 comes about 25 ms late.
- Motion that repeats has a seam. Check the frames on both sides of the moment a loop starts over, not only the middle of the loop.

## Troubleshooting

- "TD is not responding": TD is not running, or the bridge is not loaded. Use `td.py open FILE.toe` or `td.py setup`.
- `open` says the loader DAT looks for the bridge where it is not: the .toe was saved on another computer. Close TD and run `td.py open FILE.toe --install`, which points the DAT at this bridge and keeps the original as `.bak`.
- On Windows, `td.py` prints UTF-8. When another program reads its output as cp1252 and shows garbled Japanese, read it as UTF-8 (`PYTHONIOENCODING` is not needed).
- Nothing cooks: nothing is looking at the output. Open a viewer.
- Built it but no image: check `err`, the `camera` and `geometry` of the Render TOP, the render flag and the camera position (`tz` defaults to 5), in that order.
- Set a value but nothing changes: check the mode with `par PATH NAME --all`. A constant has no effect while an expression or export is in place.
