import time
from tkinter import ttk

import pytest

from site_service import detected_site
from workspace import Workspace


def test_duplicate_agent_is_rejected_by_endpoint_and_identity(tmp_path):
    workspace = Workspace(tmp_path)
    site = dict(name='首个站点',mode='ssh',host='train.example',ssh_port='22',
                directory='/opt/rail-agent',instance='agent-instance',host_key='verified-host-key')
    workspace.register_site('first',site)
    with pytest.raises(ValueError,match='首个站点'):
        workspace.register_site('alias',dict(site,host='192.0.2.2',ssh_port='2222'))
    with pytest.raises(ValueError,match='首个站点'):
        workspace.register_site('alias',dict(site,host='TRAIN.EXAMPLE.',ssh_port='022',instance=None,host_key=None))
    assert workspace.get('site','alias') is None


def test_manager_transport_uses_java():
    import inspect
    from site_service import operate
    assert 'shlex.quote(java)' in inspect.getsource(operate)


def test_site_screen_routes_import_install_test_and_start(tmp_path, monkeypatch):
    import app as desktop
    import desktop_windows as ui

    monkeypatch.setattr(desktop,'BASE',tmp_path)
    (tmp_path/'agent-package.zip').touch()
    calls = []
    started = set()
    credentials = {}
    jump_calls = []
    monkeypatch.setattr(ui.windows_credentials,'save',lambda key,secret: credentials.update({key:secret}))
    monkeypatch.setattr(ui.windows_credentials,'read',lambda key: credentials[key])
    monkeypatch.setattr(ui.windows_credentials,'delete',lambda key:credentials.pop(key,None))

    def info(site):
        path = site['directory']
        exists = path!='/opt/new-agent' or path in started
        return dict(installed=exists,registered=exists,process=path in started,pid=123,
                    directory=path,port=8111 if exists else None,settings={},problem=None,instance=path)

    def operate(site,secret,action,bundle=None,**options):
        calls.append((site['directory'],action))
        if site.get('jump'):
            jump_calls.append((action, site['host'], secret, options.get('jump_secret')))
        if action in ('install','start'):
            started.add(site['directory'])
        if action=='configure-port': return {'deferred':False}
        return info(site)

    def detect(site,key,secret,result=None,include_disk=False,progress=None,**options):
        result = result or operate(site,secret,'check')
        return dict(info=result,site=detected_site(site,result),checks=['检测结果'],
                    config={'version':'2.1.0','lines':[]} if result['process'] else None,
                    disk={'usable':1024} if result['process'] and include_disk else None)

    monkeypatch.setattr(ui,'operate',operate)
    monkeypatch.setattr(ui,'detect',detect)
    monkeypatch.setattr(ui.Agent,'api',lambda *a,**k: (_ for _ in ()).throw(ValueError('自动加载失败夹具')))
    monkeypatch.setattr(ui.Agent,'configuration',lambda *a,**k: (_ for _ in ()).throw(ValueError('Agent 停止')))

    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    def widgets(parent, kind):
        return {w['text']:w for w in descendants(parent) if isinstance(w,kind)}

    def wait_until(app, predicate):
        end = time.monotonic()+5
        while not predicate() and time.monotonic()<end:
            app.update()
            time.sleep(.025)
        assert predicate()

    root = desktop.App()
    try:
        root.windows.sites()
        win = root.windows.open_windows['Agent管理']
        sidebar_plus = widgets(win,ttk.Button)['+']
        local = next(w for w in descendants(win) if isinstance(w,ttk.Notebook)).winfo_children()[0]
        actions = widgets(local,ttk.Button)
        notices=[]
        monkeypatch.setattr(ui.messagebox,'showinfo',lambda title,text,**kwargs:notices.append((title,text)))
        popups=[w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel)]
        root.windows.show_site_detection(win,'fixture','',dict(passed=True,info={},site={}))
        assert notices==[('测试通过','测试通过')]
        assert [w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel)]==popups
        assert set(actions)=={'测试','保存','取消'}
        delete=widgets(win,ttk.Button)['−']
        assert delete.master==sidebar_plus.master
        assert actions['保存'].master==actions['测试'].master
        assert actions['测试'].pack_info()['side']=='left'
        assert actions['保存'].pack_info()['side']=='right'
        assert isinstance(win.status_entry,ttk.Label)
        notebook=next(w for w in descendants(win) if isinstance(w,ttk.Notebook))
        assert [notebook.tab(page,'text') for page in notebook.tabs()]==['部署信息','属性']
        assert not any(isinstance(w,ttk.LabelFrame) and w['text']=='Agent名称' for w in descendants(local))
        assert actions['保存'].instate(['disabled']) and actions['取消'].instate(['disabled'])
        inputs = {w['text']:w.master.grid_slaves(row=w.grid_info()['row'],column=1)[0]
                  for w in descendants(local) if isinstance(w,ttk.Label) and w.grid_info()
                  and w.master.grid_slaves(row=w.grid_info()['row'],column=1)}

        def fill(key,host='same.example',path='/opt/old-agent'):
            wait_until(root,lambda:not win.running)
            notebook=next(w for w in descendants(win) if isinstance(w,ttk.Notebook))
            notebook.select(1)
            sidebar_plus.invoke()
            assert notebook.index(notebook.select())==0
            for field,value in {'Agent名称':key,'IP 地址':host,
                                'SSH 用户名':'operator','SSH 密码':'fixture','部署目录':path}.items():
                inputs[field].delete(0,'end')
                inputs[field].insert(0,value)

        assert inputs['IP 地址'].master==inputs['SSH 端口'].master
        assert int(inputs['SSH 端口'].grid_info()['row'])==int(inputs['IP 地址'].grid_info()['row'])+1
        fill('original')
        actions['测试'].invoke()
        wait_until(root,lambda:not win.running)
        assert not root.workspace.listing('site') and not credentials
        popup = next(w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel))
        assert '启动服务' in widgets(popup,ttk.Button)
        popup.destroy()

        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        original=next(key for key,site in root.workspace.listing('site') if site['name']=='original')
        assert root.workspace.get('site',original)['agent_port']=='8111'
        assert calls==[('/opt/old-agent','check')]*2
        assert actions['保存'].instate(['disabled'])
        assert not actions['测试'].instate(['disabled'])
        assert inputs['IP 地址'].instate(['disabled'])
        assert inputs['SSH 用户名'].instate(['disabled'])
        assert inputs['部署目录'].instate(['disabled'])
        inputs['Agent名称'].delete(0,'end')
        inputs['Agent名称'].insert(0,'changed')
        assert not actions['保存'].instate(['disabled'])
        actions['取消'].invoke()
        assert inputs['Agent名称'].get()=='original'
        assert actions['保存'].instate(['disabled']) and actions['取消'].instate(['disabled'])
        inputs['Agent名称'].delete(0,'end')
        inputs['Agent名称'].insert(0,'renamed')
        inputs['SSH 密码'].insert(0,'updated-fixture')
        inputs['SSH 端口'].delete(0,'end')
        inputs['SSH 端口'].insert(0,'2222')
        inputs['通讯端口'].delete(0,'end')
        inputs['通讯端口'].insert(0,'8222')
        monkeypatch.setattr(ui,'operate',lambda *a,**k:{'deferred':True})
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        assert root.workspace.get('site',original)['agent_port']=='8111'
        assert inputs['通讯端口'].get()=='8222'
        for popup in list(win.winfo_children()):
            if isinstance(popup,ui.tk.Toplevel): popup.destroy()
        monkeypatch.setattr(ui,'operate',operate)
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        assert calls[-1]==('/opt/old-agent','configure-port')
        record=root.workspace.get('site',original)
        assert (record['name'],record['ssh_port'],record['agent_port'])==('renamed','2222','8222')
        assert credentials[original]=='updated-fixture'
        assert inputs['SSH 密码'].get()==''
        listing=next(w for w in descendants(win) if isinstance(w,ui.tk.Listbox))
        assert listing.get(0)=='renamed'
        assert actions['保存'].instate(['disabled']) and actions['取消'].instate(['disabled'])
        wait_until(root,lambda:not win.running)
        notebook=next(w for w in descendants(win) if isinstance(w,ttk.Notebook))
        notebook.select(1)
        root.update()
        wait_until(root,lambda:not win.running)
        config_button=widgets(win,ttk.Button)['保存配置']
        assert config_button.instate(['disabled'])
        monkeypatch.setattr(ui.Agent,'api',lambda *a,**k:dict(values={},activeJobs='/data/jobs',pendingRestart=False,revision='fixture'))
        notebook=next(w for w in descendants(win) if isinstance(w,ttk.Notebook))
        notebook.select(0)
        root.update()
        notebook.select(1)
        wait_until(root,lambda:not config_button.instate(['disabled']))
        assert not win.running
        minimum_label=next(w for w in descendants(win) if isinstance(w,ttk.Label) and w['text']=='最低可用空间（GB）')
        minimum_entry=next(w for w in minimum_label.master.winfo_children() if isinstance(w,ttk.Entry))
        assert minimum_entry.get()=='10'

        wait_until(root,lambda:not win.running)
        sidebar_plus.invoke()
        assert listing.get('active')=='新建Agent'
        assert listing.get(listing.curselection()[0])=='新建Agent'
        assert actions['保存'].instate(['!disabled'])
        count=listing.size()
        sidebar_plus.invoke()
        assert listing.size()==count
        index=next(i for i in range(listing.size()) if listing.get(i)=='renamed')
        listing.selection_clear(0,'end')
        listing.selection_set(index)
        listing.event_generate('<<ListboxSelect>>')
        root.update()
        wait_until(root,lambda:not win.running)
        assert '新建Agent' not in listing.get(0,'end')
        assert len(root.workspace.listing('site'))==1
        inputs['Agent名称'].delete(0,'end')
        inputs['Agent名称'].insert(0,'keep-edit')
        listing.event_generate('<<ListboxSelect>>')
        root.update()
        assert inputs['Agent名称'].get()=='keep-edit'
        actions['取消'].invoke()
        fill('failed-save','192.0.2.123','/opt/failed-save')
        monkeypatch.setattr(ui,'operate',lambda *a,**k: (_ for _ in ()).throw(ValueError('fixture deployment failed')))
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        assert not any(site['name']=='failed-save' for _,site in root.workspace.listing('site'))
        assert inputs['IP 地址'].get()=='192.0.2.123'
        assert '新建Agent' in listing.get(0,'end')
        for popup in list(win.winfo_children()):
            if isinstance(popup,ui.tk.Toplevel): popup.destroy()
        actions['取消'].invoke()
        assert '新建Agent' not in listing.get(0,'end')
        wait_until(root,lambda:not win.running)
        monkeypatch.setattr(ui,'operate',operate)

        fill('duplicate-local')
        inputs['SSH 端口'].delete(0,'end')
        inputs['SSH 端口'].insert(0,'2222')
        before=list(calls)
        inputs['SSH 密码'].delete(0,'end')
        actions['测试'].invoke()
        assert calls==before and not win.running
        duplicate_popup=next(w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel))
        assert any('该 Agent 已登记在Agent' in w.get('1.0','end') for w in descendants(duplicate_popup) if isinstance(w,ui.tk.Text))
        duplicate_popup.destroy()
        actions['取消'].invoke()
        wait_until(root,lambda:not win.running)

        fill('alias','192.0.2.2')
        monkeypatch.setattr(ui,'detect',lambda *a,**k:pytest.fail('Duplicate Agent must be rejected before HTTP/HDFS checks'))
        actions['测试'].invoke()
        wait_until(root,lambda:not win.running)
        popup=next(w for w in win.winfo_children() if isinstance(w,ui.tk.Toplevel))
        assert any('该 Agent 已登记在Agent' in w.get('1.0','end') for w in descendants(popup) if isinstance(w,ui.tk.Text))
        popup.destroy()
        monkeypatch.setattr(ui,'detect',detect)
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        assert '已登记' in win.status.get() and not any(site['name']=='alias' for _,site in root.workspace.listing('site'))

        root.workspace.put('settings','last_site',original)
        root.windows.download()
        download = root.windows.open_windows['数据下载']
        wait_until(root,lambda:not download.running)
        widgets(download,ttk.Button)['连接 / 刷新'].invoke()
        wait_until(root,lambda:not download.running)
        popup = next(w for w in download.winfo_children() if isinstance(w,ui.tk.Toplevel))
        widgets(popup,ttk.Button)['启动服务'].invoke()
        wait_until(root,lambda:download.connected==original)
        assert ('/opt/old-agent','start') in calls

        actions['取消'].invoke()
        wait_until(root,lambda:not win.running)
        pending='pending-record'
        root.workspace.register_site(pending,dict(name='pending',mode='ssh',deployed=False,host='pending.example',user='operator',directory='/opt/pending-agent',ssh_port='22',agent_port='8099',ssh_auth='密码'))
        credentials[pending]='fixture'
        wait_until(root,lambda:not win.running)
        sidebar_plus.invoke()
        index=next(i for i in range(listing.size()) if listing.get(i)=='pending')
        listing.selection_clear(0,'end')
        listing.selection_set(index)
        listing.event_generate('<<ListboxSelect>>')
        root.update()
        assert actions['保存'].instate(['!disabled'])
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        assert root.workspace.get('site',pending)['deployed'] is True

        fill('fresh',path='/opt/new-agent')
        jump_switch = widgets(local,ttk.Checkbutton)['通过跳板机连接']
        jump_switch.invoke()
        win.minsize(680,420)
        win.geometry('800x460')
        root.update()
        canvas = next(w for w in descendants(local) if isinstance(w,ui.tk.Canvas))
        scrollbar = next(w for w in descendants(local) if isinstance(w,ttk.Scrollbar))
        directory_entry = inputs['部署目录']
        assert canvas.yview()[1] < 1
        assert scrollbar.winfo_viewable()
        assert directory_entry.winfo_rooty() >= canvas.winfo_rooty()+canvas.winfo_height()
        jump_switch.event_generate('<MouseWheel>',delta=-120)
        root.update()
        assert canvas.yview()[0] > 0
        scrollbar.tk.call(scrollbar.cget('command'), 'moveto', 1)
        root.update()
        assert canvas.yview()[1] == 1
        assert directory_entry.winfo_rooty()+directory_entry.winfo_height() <= canvas.winfo_rooty()+canvas.winfo_height()
        for action in actions.values():
            assert action.winfo_viewable()
            assert action.winfo_rooty() >= canvas.winfo_rooty()+canvas.winfo_height()
            assert action.winfo_rooty()+action.winfo_height() <= local.winfo_rooty()+local.winfo_height()
        for label,value in {'跳板机地址':'gateway.example','跳板机 SSH 用户名':'gateway-user',
                            '跳板机 SSH 密码':'gateway-pass'}.items():
            inputs[label].insert(0,value)
        actions['测试'].invoke()
        wait_until(root,lambda:not win.running)
        assert jump_calls==[('check','same.example','fixture','gateway-pass')]
        assert not any(secret=='gateway-pass' for secret in credentials.values())
        for popup in list(win.winfo_children()):
            if isinstance(popup,ui.tk.Toplevel): popup.destroy()
        actions['保存'].invoke()
        wait_until(root,lambda:not win.running)
        fresh_key=next(key for key,site in root.workspace.listing('site') if site['name']=='fresh')
        assert root.workspace.get('site',fresh_key)['agent_port']=='8111'
        assert calls[-2:]==[('/opt/new-agent','check'),('/opt/new-agent','install')]
        fresh = root.workspace.get('site',fresh_key)
        assert fresh['deployed'] is True
        assert fresh['jump']['host']=='gateway.example'
        assert 'gateway-pass' not in str(fresh)
        assert credentials[fresh['jump']['credential_key']]=='gateway-pass'
        assert jump_calls[-2:]==[('check','same.example','fixture','gateway-pass'),
                                 ('install','same.example','fixture','gateway-pass')]
        assert inputs['跳板机 SSH 密码'].get()==''
        assert actions['保存'].instate(['disabled'])
    finally:
        root.close_app()


def test_management_login_uses_ssh_without_prompt(monkeypatch):
    import desktop_windows as ui
    from agent_client import AgentError
    calls=[]
    class Agent:
        site={'mode':'ssh'}
        key='test'
        ssh_secret='fixture'
        def api(self,path,payload): calls.append((path,payload))
    class Window:
        def progress(self,message): pass
        def run(self,action,done,on_error=None): done(action())
    def operate(site,secret,action,**kwargs):
        assert secret=='fixture' and action=='credentials'
        return {'token':'fixture-token'}
    monkeypatch.setattr(ui,'operate',operate)
    count=[]
    def action():
        count.append(1)
        if len(count)==1: raise AgentError('需要管理会话',403)
        return {'loaded':True}
    results=[]
    ui.DesktopWindows.admin_request(object(),Window(),Agent(),action,results.append)
    assert results==[{'loaded':True}]
    assert calls==[('/api/system/login',{'token':'fixture-token'})]


def test_management_open_does_not_contact_server(tmp_path,monkeypatch):
    import app as desktop
    import desktop_windows as ui
    monkeypatch.setattr(desktop,'BASE',tmp_path)
    calls=[]
    monkeypatch.setattr(ui.Agent,'api',lambda *a,**k:calls.append('http'))
    monkeypatch.setattr(ui,'operate',lambda *a,**k:calls.append('manager'))
    root=desktop.App()
    try:
        root.workspace.register_site('existing',dict(name='existing',mode='ssh',host='host',user='user',directory='/data/agent',ssh_port='22',agent_port='8099'))
        root.windows.sites()
        win=root.windows.open_windows['Agent管理']
        until=time.monotonic()+.3
        while time.monotonic()<until:
            root.update()
            time.sleep(.01)
        assert calls==[] and not win.running
        assert win.minsize()[1]>=760
        root.update()
        height=win.status_entry.winfo_height()
        win.status.set('failure detail\n'*200)
        root.update()
        assert win.status_entry.winfo_height()==height
        assert '\n' not in win.status_entry.display.get()
        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)
        notebook=next(w for w in descendants(win) if isinstance(w,ttk.Notebook))
        properties = notebook.nametowidget(notebook.tabs()[1])
        disk_button = next(w for w in descendants(properties)
                           if isinstance(w, ttk.Button) and w.cget('text') == 'Agent 磁盘管理')
        assert disk_button.instate(['!disabled'])
        routed = []
        monkeypatch.setattr(root.windows, 'result_form', lambda window, body, key: routed.append(key))
        disk_button.invoke()
        assert routed == ['existing']
        assert 'Agent 磁盘管理 · existing' in root.windows.open_windows
        widths={}
        for x in range(notebook.winfo_width()):
            try:
                index=notebook.index('@%s,15'%x)
                widths[index]=widths.get(index,0)+1
            except ui.tk.TclError:
                pass
        assert len(widths)==2 and abs(widths[0]-widths[1])<=2, widths
        assert notebook['style']==root.tabs['style']=='Rail.TNotebook'
        style=ttk.Style(win)
        assert style.layout('Rail.TNotebook.Tab')[0][0]==style.layout('TNotebook.Tab')[0][0]
        assert style.lookup('Rail.TNotebook.Tab','padding')==style.lookup('TNotebook.Tab','padding')
        tab_font=style.lookup('Rail.TNotebook.Tab','font')
        longest=max(root.tk.getint(root.tk.call('font','measure',tab_font,notebook.tab(page,'text')))
                    for page in notebook.tabs())
        assert min(widths.values())>=longest+40
        for page in notebook.tabs():
            notebook.select(page)
            root.update()
            for widget in descendants(win.nametowidget(page)):
                if isinstance(widget,ttk.Button) and widget.winfo_ismapped():
                    assert widget.winfo_height()>=widget.winfo_reqheight()
                    assert widget.winfo_y()+widget.winfo_height()<=widget.master.winfo_height()
        popup=ui.messagebox.text_window(win,'long notice','line\n'*1000)
        root.update()
        assert popup.resizable()==(0,0)
        assert popup.winfo_width()==760 and popup.winfo_height()==480
        text=next(w for w in descendants(popup) if isinstance(w,ui.tk.Text))
        assert text['state']=='disabled'
        text.yview_moveto(1)
        assert text.yview()[0]>0
        popup.destroy()
        def cancel_notice():
            for popup in win.winfo_children():
                if isinstance(popup,ui.tk.Toplevel) and popup.title()=='confirm notice':
                    for widget in descendants(popup):
                        if isinstance(widget,ttk.Button) and widget['text']=='取消':
                            widget.invoke()
                            return
        win.after(100,cancel_notice)
        assert ui.messagebox.askyesno('confirm notice','line\n'*1000,parent=win) is False

    finally:
        root.close_app()
