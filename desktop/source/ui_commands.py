"""Shared desktop menus and keyboard activation."""
import tkinter as tk
from tkinter import ttk


def bind_action(widget, sequence, action):
    def invoke(_event):
        action()
        return 'break'
    widget.bind(sequence, invoke)


def menu_button(parent, text, commands, **options):
    button = ttk.Menubutton(parent, text=text, **options)
    menu = tk.Menu(button, tearoff=False)
    for label, command in commands:
        menu.add_command(label=label, command=command)
    button.configure(menu=menu)
    return button, menu


def tree_actions(tree, open_row, commands, update=None):
    menu = tk.Menu(tree, tearoff=False)
    for label, command in commands:
        menu.add_command(label=label, command=command)

    def open_at(event):
        row = tree.identify_row(event.y)
        if row:
            tree.selection_set(row)
            tree.focus(row)
            open_row()
        return 'break'

    def show(x, y):
        if update:
            update(menu)
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return 'break'

    def open_context(event):
        row = tree.identify_row(event.y)
        if not row:
            return 'break'
        tree.selection_set(row)
        tree.focus(row)
        tree.focus_set()
        return show(event.x_root, event.y_root)

    def keyboard_context(_event):
        rows = tree.selection()
        if not rows:
            return 'break'
        tree.see(rows[0])
        box = tree.bbox(rows[0])
        y = box[1] + box[3] if box else 0
        return show(tree.winfo_rootx()+16, tree.winfo_rooty()+y)

    tree.bind('<Double-1>', open_at)
    bind_action(tree, '<Return>', open_row)
    bind_action(tree, '<KP_Enter>', open_row)
    tree.bind('<Button-3>', open_context)
    tree.bind('<Shift-F10>', keyboard_context)
    tree.bind('<Menu>', keyboard_context)
    return menu
