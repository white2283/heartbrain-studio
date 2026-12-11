"""Drive the portable dashboard with real Edge, synthetic HTTP/WS and isolated storage."""
import asyncio
import base64
import json
import os
import subprocess as sp
import sys
import tempfile
from pathlib import Path
from aiohttp import ClientSession, web
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from companion.console import Studio

async def fixture(req):
    if req.path == '/ws':
        sock = web.WebSocketResponse()
        await sock.prepare(req)
        async for msg in sock:
            pass
        return sock
    paths = {'/get_login_info': {'status': 'ok', 'retcode': 0, 'data': {'nickname': '测试伙伴', 'user_id': 37}}, '/get_group_list': {'status': 'ok', 'retcode': 0, 'data': [{'group_id': 31, 'group_name': '合成测试群'}]}, '/v1/chat/completions': {'choices': [{'message': {'content': '收到测试问候'}}], 'usage': {'prompt_tokens': 12, 'completion_tokens': 6}}}
    return web.json_response(paths.get(req.path, {'status': 'ok', 'retcode': 0, 'data': {}}))

async def verify():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        base = Path(tmp)
        stub = web.Application()
        stub.router.add_route('*', '/{path:.*}', fixture)
        runner = web.AppRunner(stub, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = runner.addresses[0][1]
        studio = Studio(base / 'studio')
        await studio.start()
        profile = base / 'profile'
        edge = Path(os.environ['ProgramFiles(x86)']) / 'Microsoft/Edge/Application/msedge.exe'
        process = sp.Popen([str(edge), '--headless', '--disable-gpu', '--disable-background-networking', '--no-first-run', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', '--remote-debugging-port=0', '--user-data-dir=' + str(profile), 'about:blank'], stdout=sp.DEVNULL, stderr=sp.DEVNULL, creationflags=sp.CREATE_NO_WINDOW)
        try:
            async with ClientSession() as http:
                pf = profile / 'DevToolsActivePort'
                async with asyncio.timeout(30):
                    while not pf.exists():
                        await asyncio.sleep(0.12)
                devport = pf.read_text().splitlines()[0]
                tabs = await (await http.get('http://127.0.0.1:' + devport + '/json/list')).json()
                tab = next((t for t in tabs if t['type'] == 'page'))
                async with http.ws_connect(tab['webSocketDebuggerUrl'], max_msg_size=8 * 1024 ** 2) as ws:
                    seq = 0
                    errors = []
                    external = set()
                    events = []

                    async def call(method, **params):
                        nonlocal seq
                        seq += 1
                        await ws.send_json({'id': seq, 'method': method, 'params': params})
                        async with asyncio.timeout(15):
                            while True:
                                m = await ws.receive_json()
                                if m.get('method') == 'Runtime.exceptionThrown':
                                    errors.append(m['params']['exceptionDetails'].get('exception', {}).get('description', 'exception')[:350])
                                if m.get('method') == 'Network.eventSourceMessageReceived':
                                    events.append(json.loads(m['params']['data']).get('stage'))
                                if m.get('method') == 'Network.requestWillBeSent':
                                    u = m['params']['request']['url']
                                    if u.startswith(('http://', 'https://')) and (not u.startswith('http://127.0.0.1:')):
                                        external.add(u)
                                if m.get('id') == seq:
                                    assert 'error' not in m, m.get('error')
                                    return m.get('result', {})

                    async def js(expr):
                        res = await call('Runtime.evaluate', expression=expr, returnByValue=True, awaitPromise=True)
                        if 'exceptionDetails' in res:
                            raise AssertionError(str(res['exceptionDetails'])[:500])
                        return res['result'].get('value')

                    async def wait(expr):
                        try:
                            async with asyncio.timeout(8):
                                while not await js(expr):
                                    await asyncio.sleep(0.1)
                        except TimeoutError:
                            raise AssertionError(expr + ' ; screen: ' + str(await js("document.body.innerText.slice(-300)+(document.querySelector('#toast')?.textContent||'')")) + str((errors, events)))

                    async def click(name):
                        exp = 'Array.from(document.querySelectorAll("button")).find(v=>v.textContent===' + json.dumps(name) + ')'
                        await wait('Boolean(' + exp + ')')
                        await js(exp + '.click()')

                    async def setf(label, value):
                        exp = 'Array.from(document.querySelectorAll("label.field")).find(l=>l.firstChild.textContent===' + json.dumps(label) + ').querySelector("input,select,textarea")'
                        await js('(()=>{const f=' + exp + ';f.value=' + json.dumps(value) + ';f.dispatchEvent(new Event("change",{bubbles:true}));})()')

                    def has(t):
                        return 'document.body.innerText.includes(' + json.dumps(t) + ')'
                    await call('Page.enable')
                    await call('Runtime.enable')
                    await call('Network.enable')
                    await call('Page.navigate', url=studio.launch_url())
                    await wait(has('连接本地 NapCat'))
                    await setf('HTTP 服务端', f'http://127.0.0.1:{port}')
                    await setf('正向 WebSocket 服务端', f'ws://127.0.0.1:{port}/ws')
                    await click('一键测试 OneBot 连接')
                    await wait(has('测试伙伴'))
                    await click('保存并继续')
                    await wait(has('绑定主人与群聊'))
                    await setf('主人 QQ', '42')
                    await click('读取小号已加入的群')
                    await wait(has('合成测试群'))
                    await js("document.querySelector('.group-list input').click()")
                    await click('保存并继续')
                    await wait(has('接入聊天模型'))
                    await setf('聊天渠道', 'Ollama')
                    await setf('OpenAI 兼容 Base URL', f'http://127.0.0.1:{port}/v1')
                    await click('发送测试对话')
                    await wait(has('收到测试问候'))
                    await click('保存并继续')
                    await wait(has('塑造你的伙伴'))
                    await setf('昵称', '测试星')
                    await click('启动工作台')
                    await wait(has('实时连接'))
                    await wait('Boolean(document.querySelector(".stagegrid"))')
                    run = studio.runtime
                    turn = run.bus.start('private:42', 'private', run.clock())
                    turn.emit('debounce', fragments=['合成的清晨问候'], ms=3)
                    turn.emit('media_storyboard', count=0, specs=[])
                    turn.emit('recall_and_gate', inbound_text='一声早安', hits=[], whispers=['角色听见一声早安'])
                    turn.emit('thought_decoded', system_prompt='合成系统指令', user_prompt='合成用户指令', inner_sense='合成角色速记', visible_output='早安，朋友', model='local-fixture')
                    turn.emit('delivered', bubbles=['早安，朋友'], delivery_status='sent')
                    turn.emit('hippocampus_done', status='done')
                    await run.bus.flush()
                    await wait(has('合成角色速记'))
                    await click('五步全展开')
                    await wait('document.querySelectorAll(".microscope .micro-block").length===5')
                    await js('Array.from(document.querySelectorAll("summary")).find(s=>s.textContent.includes("System Prompt")).click()')
                    await wait(has('合成系统指令'))
                    await wait(has('合成用户指令'))

                    async def screenshot(name):
                        target = Path(__file__).resolve().parents[1] / 'build' / 'workbench-verification'
                        target.mkdir(parents=True, exist_ok=True)
                        data = await call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
                        (target / (name + '.png')).write_bytes(base64.b64decode(data['data']))
                    await call('Emulation.setDeviceMetricsOverride', width=1440, height=1000, deviceScaleFactor=1, mobile=False)
                    await screenshot('live-desktop')
                    await click('毫秒瀑布流')
                    await wait(has('毫秒级底层神经脉冲瀑布流'))
                    await click('单步显微镜')
                    await js("document.querySelectorAll('.stagegrid button')[2].click()")
                    await wait(has('主脑推理 · 视觉副脑 · 工具链'))
                    await click('▷ 慢放重演')
                    await wait(has('结束回放'))
                    await click('结束回放')
                    vent=run.bus.start('private:42','group_vent',run.clock())
                    vent.emit('debounce',count=1,fragments=['在群里被要求安静'])
                    vent.emit('recall_and_gate',pending_count=1,latest_event_at=run.clock()-190,topic='委屈倾诉')
                    vent.emit('thought_decoded',inner_sense='想找熟人聊聊',visible_output='想和你待一小会',model='local-fixture')
                    vent.emit('delivered',bubbles=['想和你待一小会'],delivery_status='sent',receipts=1)
                    vent.emit('hippocampus_done',status='working_updated',vented_count=1,working_topic={'topic':'接住小窗话题'})
                    await run.bus.flush()
                    await click('委屈倾诉')
                    await wait("document.querySelectorAll('.trace-row').length===1 && document.querySelector('.trace-row').textContent.includes('委屈倾诉')")
                    await js("document.querySelector('.trace-row').click()")
                    await click('五步全展开')
                    await wait(has('接住小窗话题'))
                    assert await js("document.querySelectorAll('.microscope .micro-block').length===5")
                    await click('仪表与统计')
                    await wait(has('每日 Token 消耗'))
                    await click('近 14 天')
                    await wait("document.querySelector('.chips .active').textContent==='近 14 天'")
                    await click('近 30 天')
                    await click('按业务模块')
                    await click('按用途')
                    assert await js("document.querySelectorAll('#view svg').length>8")
                    await screenshot('analytics-desktop')
                    await click('记忆与书房')
                    await wait(has('新增记忆'))

                    async def fill(selector, value):
                        await js('(()=>{const a=document.querySelector(' + json.dumps(selector) + ');a.value=' + json.dumps(value) + ";a.dispatchEvent(new Event('input',{bubbles:true}));})()")
                    await fill('input[placeholder^="记录一句"]', '合成记忆')
                    await click('新增记忆')
                    await wait(has('合成记忆'))
                    await fill('[aria-label="读书卡标题"]', '合成阅读')
                    await fill('[aria-label="笔记正文"]', '书页上的夏天')
                    await click('保存读书卡')
                    await wait(has('书页上的夏天'))
                    await click('灵魂与人设')
                    await wait(has('导出人设卡 JSON'))
                    download = base / 'cards'
                    download.mkdir()
                    await call('Browser.setDownloadBehavior', behavior='allow', downloadPath=str(download))
                    await click('📤 导出人设卡 JSON')
                    async with asyncio.timeout(8):
                        while not list(download.glob('*.persona.json')):
                            await asyncio.sleep(0.1)
                    path = next(download.glob('*.persona.json'))
                    card = json.loads(path.read_text(encoding='utf-8'))
                    assert card['nickname'] == '测试星' and card['anchors'][0]['scene'] and card['boundaries']['friend']
                    card['nickname'] = '合成星'
                    path.write_text(json.dumps(card, ensure_ascii=False), encoding='utf-8')
                    root = (await call('DOM.getDocument'))['root']['nodeId']
                    picker = (await call('DOM.querySelector', nodeId=root, selector='input[type=file]'))['nodeId']
                    await call('DOM.setFileInputFiles', nodeId=picker, files=[str(path)])
                    await wait(has('已导入「合成星」'))
                    await click('💾 保存并热更人设')
                    await wait(has('当前生效灵魂：合成星'))
                    await click('规则与限流')
                    await wait(has('群聊委屈私聊倾诉开关'))
                    await fill('[aria-label="触发倾诉的连续冷场次数"]', '3')
                    await click('保存倾诉规则')
                    await wait("document.querySelector('[aria-label=触发倾诉的连续冷场次数]').value==='3'")
                    async with asyncio.timeout(5):
                        while studio.settings.value.get('tuning',{}).get('vent_ignore_threshold')!=3:
                            await asyncio.sleep(.05)
                    assert studio.runtime.cfg['vent_ignore_threshold']==3
                    await wait(has('易重名唤醒词'))
                    await fill('[aria-label="易重名唤醒词"]', '合成词')
                    await click('保存唤醒与过滤规则')
                    await wait(has('规则已热更新'))
                    await click('群控与保险箱')
                    await wait(has('局域网访问'))
                    await wait(has('绘图工具'))
                    await click('立即创建在线热备份')
                    await wait(has('companion-'))
                    tabs = {'实时思维流': '神经链路', '仪表与统计': '每日 Token 消耗', '记忆与书房': '新增记忆', '灵魂与人设': '导出人设卡', '规则与限流': '易重名唤醒词', '群控与保险箱': '局域网访问'}
                    for width, height in [(1440, 1000), (390, 844)]:
                        await call('Emulation.setDeviceMetricsOverride', width=width, height=height, deviceScaleFactor=1, mobile=False)
                        for title, loaded in tabs.items():
                            await click(title)
                            await wait(has(loaded))
                            sizes = await js('[document.documentElement.scrollWidth,innerWidth]')
                            assert sizes[0] <= sizes[1], (title, width, sizes)
                            if width == 390 and title == '仪表与统计':
                                await wait("document.querySelector('#toast').hidden")
                                await screenshot('analytics-mobile')
                    assert studio.settings.value['groups'] == ['31']
                    assert studio.settings.value['persona']['nickname'] == '合成星'
                    assert studio.settings.value['tuning']['ambiguous_wake_words'] == ['合成词']
                    assert not errors and (not external), (errors, len(external))
                    print('PASS: four-step onboarding, connection probes, six workspaces at 1440/390, native SSE, filtered group vent trace and live policy, five-stage microscope, assembled prompts, waterfall, replay, charts, settings, owner memory, book, persona, policy, backup; JS exceptions=0 and external requests=0')
        finally:
            process.terminate()
            await asyncio.to_thread(process.wait, 10)
            await studio.stop()
            await runner.cleanup()
if __name__ == '__main__':
    asyncio.run(verify())
