const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs');
const html=()=>fs.readFileSync('web/index.html','utf8');

test('a navegacao de ferramentas fica no menu lateral e sem etapas',()=>{
 const h=html();
 const rail=h.indexOf('class="device-tool-rail tool-router"');
 assert.doesNotMatch(h.slice(rail, h.indexOf('</nav>', rail)), /analysis-tabs/);
 assert.ok(rail>h.indexOf('class="sidebar-scroll"') && rail<h.indexOf('id="workspaceDeviceSection"'));
 assert.doesNotMatch(h,/class="phase-spine"|data-phase="engagement"|id="phaseNextAction"/);
 for(const tab of ['device-tools','reverse','dast','frida','proxy','logs']) assert.match(h,new RegExp(`data-tab="${tab}"`));
});
test('o contador de evidencias vive no popup de evidencias',()=>{
 const h=html();
 assert.ok(h.indexOf('id="evidenceCount"')>h.indexOf('id="evidenceDialog"'),'evidenceCount deve viver dentro do dialog de evidencias');
});
test('a navegacao paralela por grupos foi removida',()=>{
 assert.doesNotMatch(html(),/tool-group-label/);
});
test('os contratos de DOM que o JS depende continuam presentes',()=>{
 const h=html();
 for(const id of ['analysisPanel','analysisHeading','analysisClose','activeToolTitle','evidenceCount']) assert.match(h,new RegExp(`id="${id}"`));
 for(const tab of ['device-tools','files','reverse','dast','frida','proxy']) assert.match(h,new RegExp(`data-tab="${tab}"`));
 assert.doesNotMatch(h,/data-tab="evidence"/);
 assert.doesNotMatch(h,/id="analysisToggle"/);
});
test('o contador de evidencias existe exatamente uma vez',()=>{
 const matches=html().match(/id="evidenceCount"/g)||[];
 assert.equal(matches.length,1);
});
test('evidencias abre pela barra lateral do emulador',()=>{
 assert.match(html(),/id="openEvidence"[^>]*aria-label="Evidências"/);
});
test('o visor de arquivo existe com os contratos de DOM que o clique usa',()=>{
 const h=html();
 assert.match(h,/id="fileViewer"/);
 for(const id of ['fileViewerSource','fileViewerPath','fileViewerMeta','fileViewerContent','fileViewerClose']) assert.match(h,new RegExp(`id="${id}"`));
});
test('o painel Estatico tem o seletor de app proprio, antes do visor de reversePackage',()=>{
 const h=html();
 assert.match(h,/id="reverseAppPicker"/);
 // o seletor vive no cabecalho do painel estatico, junto do reversePackage
 assert.ok(h.indexOf('id="reverseAppPicker"')<h.indexOf('id="refreshApps"'),'o seletor precede o botao Atualizar apps');
});
test('o botao Ligar existe no cabecalho do palco, ao lado do Desligar',()=>{
 const h=html();
 assert.match(h,/id="powerOnDevice"/);
 // o Ligar vive no mesmo cabecalho do palco que o Desligar (closeLabButton)
 const header=h.slice(h.indexOf('id="runtimeState"'),h.indexOf('id="runtimePlaceholder"'));
 assert.match(header,/id="powerOnDevice"/);
 assert.match(header,/id="closeLabButton"/);
});
test('o cartao de identidade Android (trocar Android ID) existe no painel de ferramentas',()=>{
 const h=html();
 const at=h.indexOf('id="androidIdentityCard"');
 const open=h.slice(h.lastIndexOf('<section',at),at);
 assert.match(open,/platform-android/,'o cartao Android fica visivel so no modo Android');
 const card=h.slice(at,at+1200);
 for(const id of ['androidIdentityValue','androidIdInput','applyAndroidId','randomAndroidId']) assert.match(card,new RegExp(`id="${id}"`),id);
});
test('a sidebar recolhe com seta e reabre pela pilula "menu" (padrão de ferramentas)',()=>{
 const h=html();
 const at=h.indexOf('class="device-list"');
 const aside=h.slice(at,h.indexOf('</aside>',at));
 assert.match(aside,/id="collapseDeviceList"/,'seta de recolher no cabeçalho da sidebar');
 // reabrir usa o mesmo padrão do tab de Ferramentas (pilula menu-toggle) e diz "menu"
 assert.match(h,/class="menu-toggle" id="expandDeviceList"/);
 assert.match(h,/id="expandDeviceList"[\s\S]{0,120}>menu</);
});
test('o dialogo Novo laboratorio foi repaginado (versao sem API, 3 origens, perfil com/sem root)',()=>{
 const h=html();
 const at=h.indexOf('id="newLabDialog"');
 const dlg=h.slice(at,h.indexOf('</dialog>',at));
 // Versão mostra só o nome do Android, sem "· API NN", e sem a linha de ajuda
 assert.doesNotMatch(dlg,/· API \d/,'a versao nao deve mostrar API');
 assert.doesNotMatch(h,/id="labVersionHelp"/,'a ajuda de versao foi removida');
 // Origem: só APP Local, Play Store e Lab vazio — sem firebase/URL assinada
 assert.doesNotMatch(dlg,/value="firebase"/);
 assert.doesNotMatch(dlg,/value="signed-url"/);
 for(const v of ['upload','play-manual','empty']) assert.match(dlg,new RegExp(`value="${v}"`),v);
 // Perfil: Com root / Sem root
 assert.match(dlg,/Com root/);assert.match(dlg,/Sem root/);
 // Checkbox de APK antigo removido
 assert.doesNotMatch(h,/id="labLegacySdk"/);
 // Botão vira "Iniciar laboratório"
 assert.match(dlg,/id="createLab"[^>]*>Iniciar laboratório</);
});
test('a aba Logs existe com lista e botao limpar (erros de ADB/eventos)',()=>{
 const h=html();
 assert.match(h,/data-tab="logs"[^>]*role="tab"/);
 const at=h.indexOf('id="tab-logs"');
 const sec=h.slice(at,at+700);
 for(const id of ['logList','logEmpty','clearLogs']) assert.match(sec,new RegExp(`id="${id}"`),id);
});
test('o painel Estatico tem o cartao de proteções/RASP (fatia nutcracker)',()=>{
 const h=html();
 const panel=h.slice(h.indexOf('id="tab-reverse"'),h.indexOf('id="reverseOutput"'));
 for(const id of ['protectionScan','refreshProtections','protectionSummary','protectionList']) assert.match(panel,new RegExp(`id="${id}"`),id);
});
test('os scripts de bypass curados vivem catalogados e desabilitados na secao gated',()=>{
 const h=html();
 const gated=h.slice(h.indexOf('unavailable-scripts'));
 for(const value of ['tls-unpin-multi','root-jailbreak-bypass','anti-frida-bypass','webview-debug-enable','rasp-bypass']){
  assert.match(gated,new RegExp(`value="${value}" disabled`),value);
 }
 // o preset de RASP aponta que recebe o script revisado do operador
 assert.match(gated,/preset do operador/i);
});

test('arquivos e lab abrem a partir de Codigo e recursos',()=>{
 const h=html();const head=h.indexOf('ARQUIVOS DA ANÁLISE');const next=h.indexOf('id="tab-lab"');
 for(const tool of ['files','lab']) assert.ok(h.indexOf(`data-static-tool="${tool}"`,head)>head && h.indexOf(`data-static-tool="${tool}"`,head)<next);
});
