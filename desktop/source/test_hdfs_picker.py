from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import app
from desktop_windows import Window
from hdfs_picker import HdfsPicker


def test_hdfs_picker_navigation_selection_and_layout(tmp_path,monkeypatch):
    monkeypatch.setattr(app,'BASE',tmp_path)
    root=app.App()
    try:
        win=Window(root,'HDFS picker','1100x740')
        def entry(path,directory=False):
            return dict(path=path,name=path.rsplit('/',1)[-1],directory=directory,bytes=2048,modified=1794900256409)
        views={'':[entry('folder',True),entry('other',True),entry('a.parquet'),entry('notes.txt')],
               'folder':[entry('folder/b.parquet'),entry('folder/c.parquet')],
               'other':[entry('other/d.parquet')]}
        calls=[]
        class Agent:
            def api(self,path,params):
                calls.append((path,params.copy()))
                if params['path']=='failed':raise ValueError('fixture read failure')
                return dict(path=params['path'],root='/user/bytedatabackup',entries=views[params['path']],truncated=False)
        original_api = Agent.api
        directory = [entry(f'big/file-{i:04d}.parquet') for i in range(1002)]

        def paged_api(self,path,params):
            if params['path'] != 'big':
                return original_api(self,path,params)
            calls.append((path,params.copy()))
            matches = [item for item in directory if params.get('q','').casefold() in item['name'].casefold()]
            offset = (params['page']-1)*params['pageSize']
            return dict(path='big',root='/user/bytedatabackup',entries=matches[offset:offset+params['pageSize']],
                        page=params['page'],pages=max(1,(len(matches)+99)//100),total=len(matches),truncated=False)
        Agent.api = paged_api

        def run(fn,done,*args,on_error=None):
            try:result=fn()
            except Exception as exc:
                if on_error:on_error(exc)
                else:raise
            else:done(result)
        win.run=run
        applied=[];original=['other/d.parquet']
        picker=HdfsPicker(win,Agent(),'stable-line-id',original,lambda paths:applied.append(paths))
        root.update()
        assert calls[-1][1]==dict(line='stable-line-id',path='',page=1,pageSize=100)
        assert picker.up_button.instate(['disabled'])
        assert picker.tree.get_children()[:2]==('folder','other')
        assert picker.chosen=={'other/d.parquet'}
        # Checkboxes are hit-tested independently from name highlighting.
        box=picker.tree.bbox('a.parquet','#0')
        picker.tree.event_generate('<Button-1>',x=box[0]+8,y=box[1]+box[3]//2);root.update()
        assert picker.chosen=={'a.parquet','other/d.parquet'}
        assert picker.tree.focus()=='a.parquet'
        assert picker.tree.selection()==('a.parquet',)
        picker.set_checked(['notes.txt']);assert 'notes.txt' not in picker.chosen
        # Double-click a directory under the mouse, even if a different row is highlighted.
        picker.tree.selection_set('a.parquet');box=picker.tree.bbox('folder','name')
        picker.activate(SimpleNamespace(type=tk.EventType.ButtonPress,x=box[0]+8,y=box[1]+box[3]//2));root.update()
        assert picker.current=='folder' and picker.up_button.instate(['!disabled'])
        picker.tree.selection_set(('folder/b.parquet','folder/c.parquet'))
        picker.toggle_highlighted()
        assert {'folder/b.parquet','folder/c.parquet'}<=picker.chosen
        assert picker.chosen>=set(original)
        picker.search.set('b.parquet');picker.toggle_visible()
        assert 'folder/b.parquet' not in picker.chosen and 'folder/c.parquet' in picker.chosen
        crumbs=[w for w in picker.crumbs.winfo_children() if isinstance(w,ttk.Button)]
        assert [w['text'] for w in crumbs]==['/user/bytedatabackup','folder']
        crumbs[0].invoke();root.update()
        assert picker.current=='' and picker.search.get()==''
        picker.go('other');picker.up();assert picker.current==''
        picker.go('failed');assert not picker.loading and picker.current=='' and '读取失败' in win.status.get()
        picker.refresh_button.invoke();assert picker.current=='' and '读取失败' not in win.status.get()
        picker.go('big')
        assert picker.page==1 and picker.pages==11 and picker.total==1002
        assert len(picker.tree.get_children())==100 and picker.previous.instate(['disabled'])
        picker.set_checked(['big/file-0000.parquet'])
        assert picker.jump_button.instate(['!disabled'])
        before=len(calls)
        for invalid in ('', 'abc', '0', '12'):
            picker.page_target.set(invalid)
            picker.jump_button.invoke()
            assert len(calls)==before and picker.page==1 and '有效页码' in win.status.get()
        picker.page_target.set('11')
        picker.jump_button.invoke()
        assert len(calls)==before+1 and calls[-1][1]['page']==11
        assert picker.page_target.get()=='11'
        assert picker.tree.get_children()==('big/file-1000.parquet','big/file-1001.parquet')
        assert picker.next.instate(['disabled'])
        picker.set_checked(['big/file-1001.parquet'])
        picker.previous.invoke()
        assert picker.page==10 and picker.page_target.get()=='10'
        picker.search.set('FILE-10')
        root.after(500,root.quit)
        root.mainloop()
        assert picker.page==1 and picker.pages==1
        assert picker.jump_button.instate(['disabled'])
        picker.search.set('file-0')
        root.after(500,root.quit)
        root.mainloop()
        picker.page_target.set('2')
        picker.page_entry.focus_force()
        root.update()
        picker.page_entry.event_generate('<Return>')
        root.update()
        assert picker.page==2 and calls[-1][1]['q']=='file-0'
        assert {'big/file-0000.parquet','big/file-1001.parquet'} <= picker.chosen
        picker.search.set('FILE-1001')
        root.after(500,root.quit)
        root.mainloop()
        assert calls[-1][1]['q']=='FILE-1001' and calls[-1][1]['page']==1
        assert picker.tree.get_children()==('big/file-1001.parquet',)
        assert {'big/file-0000.parquet','big/file-1001.parquet'} <= picker.chosen
        picker.go('')
        assert picker.search.get()=='' and picker.page==1
        # Batch selection at the cap is atomic, including selections from other directories.
        picker.chosen={f'old/{i}.parquet' for i in range(99)}
        picker.set_checked(['a.parquet','folder'])
        assert len(picker.chosen)==99 and '最多选择' in win.status.get()
        picker.set_checked(['a.parquet']);assert len(picker.chosen)==100
        picker.set_checked(['folder']);assert len(picker.chosen)==100 and 'folder' not in picker.chosen
        picker.clear();assert not picker.chosen and picker.apply_button.instate(['disabled'])
        picker.set_checked(['a.parquet','folder']);picker.selected_tree.selection_set('a.parquet');picker.remove_selected()
        assert picker.chosen=={'folder'} and picker.selected_tree.get_children()==('folder',)
        assert original==['other/d.parquet'] and not applied
        win.geometry('940x620');root.update()
        assert picker.apply_button.winfo_height()>20
        assert picker.apply_button.winfo_rooty()+picker.apply_button.winfo_height()<=win.winfo_rooty()+win.winfo_height()
        texts=[w['text'] for w in picker.winfo_children() if isinstance(w,ttk.Button)]
        assert '打开目录' not in texts
        picker.apply();assert applied==[['folder']] and not win.winfo_exists()
        # Cancel closes the draft without mutating its input list or committing.
        win=Window(root,'cancel picker','1100x740');win.run=run
        picker=HdfsPicker(win,Agent(),'stable-line-id',original,lambda paths:applied.append(paths))
        picker.clear();win.close()
        assert original==['other/d.parquet'] and applied==[['folder']]
    finally:root.destroy()
