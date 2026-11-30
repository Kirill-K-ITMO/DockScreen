"""One terminal panel, one changing status line, and an abstract rotating molecule."""
import os
import time
from threading import RLock

from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from src.ui.admet_progress import molecule_frame


class QsarProgress:
    def __init__(self,console=None):
        if console is None:
            from src.ui.console import console
        self.console=console
        self.started=time.monotonic()
        self.animate=os.environ.get('DOCKSCREEN_NO_ANIMATION')!='1'
        self.message='Loading QSAR environment'
        self._live=None
        self._lock=RLock()

    def frame(self):
        with self._lock:
            art=molecule_frame((time.monotonic()-self.started)*.85 if self.animate else .55,
                               width=max(15,min(43,self.console.width-8)))
            return Panel(Group(Text(art,style='green'),Text(self.message,style='cyan',overflow='ellipsis',no_wrap=True)),
                         title='QSAR · abstract molecule',border_style='green')

    def __enter__(self):
        if self.console.is_terminal and self.console.is_interactive:
            self._live=Live(get_renderable=self.frame,console=self.console,refresh_per_second=8,
                            auto_refresh=self.animate,transient=False)
            self._live.start()
        return self

    def update(self,event):
        with self._lock:
            parts=[str(event['phase']).replace('_',' ').capitalize()]
            for key in ('model','feature'):
                if event.get(key): parts.append(str(event[key]))
            if event.get('total') is not None: parts.append(f'{event.get("completed",0)}/{event["total"]}')
            elif event.get('completed') is not None: parts.append(str(event['completed']))
            self.message=' · '.join(parts)
        if self._live: self._live.refresh()

    def __exit__(self,kind,error,tb):
        if kind: self.message='Interrupted' if issubclass(kind,KeyboardInterrupt) else 'Failed — see calculation log'
        elif not self.message.startswith('Complete'): self.message='Complete · '+self.message
        if self._live:
            self._live.update(self.frame(),refresh=True);self._live.stop()
        else: self.console.print('QSAR: '+self.message,markup=False)
        return False
