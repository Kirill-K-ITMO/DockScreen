"""Consistent short confirmation prompts, retaining full-word input compatibility."""


def confirm(console,message,*,default=False):
    while True:
        answer=console.input(message+(' [Y/n]: ' if default else ' [y/N]: ')).strip().lower()
        if not answer:return default
        if answer in ('y','yes','да','д'):return True
        if answer in ('n','no','нет','н'):return False
        console.print('Enter y or n.')
