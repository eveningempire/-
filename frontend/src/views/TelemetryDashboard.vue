<template>
<div class="telemetry">
 <header><h2>实时状态监测</h2><el-button @click="openSelector">选择数据源</el-button></header>
 <div class="toolbar"><el-tag>{{ mode === 'live' ? 'MATLAB 实时采集' : mode === 'replay' ? 'CSV 历史回放' : '未选择数据源' }}</el-tag><b>{{name}}</b><span>{{status}}</span>
  <template v-if="mode==='replay'"><el-button :loading="busy&&!playing" :disabled="(busy&&!playing)||ended" @click="toggle">{{playing?'暂停回放':'开始回放'}}</el-button><el-button :disabled="busy" @click="restartReplay">从头回放</el-button><el-select v-model="speed" class="speed" aria-label="回放速度"><el-option v-for="s in [.5,1,2,5,10,20]" :key="s" :value="s" :label="`${s} 倍速`"/></el-select></template>
  <el-button v-if="mode" :disabled="mode==='live'&&!total" @click="download">导出 CSV</el-button><el-button v-if="mode==='live'&&admin&&state!=='closed'" type="danger" plain @click="closeSession">结束采集</el-button>
  <el-button v-if="mode==='replay'" @click="router.push({path:'/fault-diagnosis',query:{dataset_id:id,...(sourceId?{source_id:sourceId}:{})}})">{{activeDataset?.batch_role==='merged'&&!sourceId?'整批检测':'检测此数据'}}</el-button>
 </div>
 <el-alert v-if="mode==='replay'&&activeDataset?.batch_role==='merged'&&!sourceId" type="info" :closable="false" :title="`${activeDataset.batch_label} · ${activeDataset.batch_info.source_count} 个测点文件同步回放，各参数分别展示`" :description="activeDataset.batch_info.alignment_note"/>
 <el-alert v-if="error" :title="error" type="error" :closable="false"/>
 <p v-if="mode" class="replay-status">{{mode==='live'?'已采集':'已播放'}} {{total}} 条<span v-if="mode==='replay'&&replayMetadata.total_rows"> / {{replayMetadata.total_rows}} 条</span><span v-if="currentTime!==null"> · 当前采样时间 {{displayValue(currentTime)}} {{timeUnit}}</span><span v-if="received"> · 最后接收 {{new Date(received).toLocaleString()}}</span></p>
 <div v-if="mode==='replay'&&replayMetadata.total_rows" class="replay-progress"><span>回放位置</span><el-slider v-model="seekPosition" :disabled="busy" :format-tooltip="value=>`${value.toFixed(1)}%`" @input="seeking=true" @change="seekReplay"/><span>{{replayProgress.toFixed(1)}}%</span></div>
 <section v-if="signals.length" class="parameter-tools">
  <div class="parameter-search"><label for="parameter-search">检索参数</label><el-select id="parameter-search" v-model="focusedSignal" filterable clearable placeholder="输入参数名称或代号，选择后单独查看"><el-option v-for="key in signals" :key="key" :value="key" :label="signalLabel(key)"/></el-select><el-button v-if="focusedSignal" @click="focusedSignal=''">返回全部参数</el-button><span>{{focusedSignal?'单参数展示':`共 ${signals.length} 个参数`}}</span></div>
  <div class="comparison-controls"><el-switch v-model="compareFilter" aria-label="滤波对比" active-text="滤波对比"/><el-select v-model="comparisonMethod" aria-label="对比滤波方法" :disabled="!compareFilter"><el-option value="moving_average" label="移动平均"/><el-option value="median" label="中值滤波"/><el-option value="exponential" label="指数平滑"/></el-select><label>滤波窗口 <el-input-number v-model="comparisonWindow" aria-label="对比滤波窗口" :min="2" :max="101" :precision="0" :disabled="!compareFilter"/></label><span>原始曲线保留，对比曲线不改变数据与检测输入。</span></div>
 </section>
 <el-empty v-if="!rows.length" :description="mode==='live'?'等待 MATLAB 上报数据':'请选择数据后开始回放'"/>
<template v-else><div class="metrics" :class="{'single-metric':focusedSignal}"><div v-for="k in visibleSignals.slice(0,4)" :key="k"><small>{{signalLabel(k)}}</small><strong :class="{'alarm-value': anomalySignals.has(k)}">{{displayValue(rows.at(-1)[k])}}</strong></div></div>
 <el-card v-if="mode==='live'" class="monitor-settings" shadow="never"><template #header><b>实时检测与滤波参数</b></template><div class="settings-row"><span>检测算法：{{algorithmLabels[activeAlgorithm]||activeAlgorithm||'基础规则'}}</span><span>滑窗 {{activeWindow}} 点 / 步长 {{activeStride}} 点</span><el-select v-model="filterMethod" @change="updateFilter" size="small" :disabled="mode!=='live'" style="width:160px"><el-option value="none" label="不滤波"/><el-option value="moving_average" label="移动平均"/><el-option value="median" label="中值滤波"/><el-option value="exponential" label="指数平滑"/></el-select><el-input-number v-model="filterWindow" @change="updateFilter" :min="3" :max="101" size="small" :disabled="mode!=='live'||filterMethod==='none'"/></div><small class="hint">滤波只作用于算法窗口输入，原始遥测仍完整保存；调整后从下一检测窗口生效。</small></el-card>
 <div class="chart-title"><h3>{{focusedSignal?'参数详情':'多参数监测看板（异常信号标红）'}}</h3><span>滚轮缩放、放大查看；检测请使用参数旁的按钮</span></div><div class="multi-charts" :class="{'single-chart':focusedSignal}"><div v-for="k in visibleSignals" :key="k" class="signal-card" :class="{'signal-alarm': anomalySignals.has(k)}"><div class="signal-head"><b>{{signalLabel(k)}}</b><div><el-tag v-if="anomalySignals.has(k)" type="danger" size="small">异常</el-tag><el-button v-if="!focusedSignal" link type="primary" @click="focusedSignal=k">单独查看</el-button><el-button link type="primary" @click="goAlarm(k)">{{mode==='replay'?'检测此参数':'查看告警'}}</el-button></div></div><ReportChart :option="chartOptions[k]" :height="focusedSignal?520:300" :title="signalLabel(k)" preserve-zoom/></div></div><h3>最新采样</h3><el-table :data="rows.slice(-20).reverse()" stripe max-height="400"><el-table-column v-for="k in visibleColumns" :key="k" :prop="k" :label="signalLabel(k)" min-width="150"/></el-table></template>
 <el-dialog v-model="selector" title="选择监测数据源" width="min(680px,94vw)" :close-on-click-modal="false">
  <el-radio-group v-model="choice"><el-radio-button label="replay">CSV 历史回放</el-radio-button><el-radio-button label="live">MATLAB 实时采集</el-radio-button></el-radio-group>
  <el-form label-position="top"><template v-if="choice==='replay'"><el-form-item label="回放范围"><el-radio-group v-model="replayScope" @change="datasetId=null"><el-radio-button label="merged">整批数据</el-radio-button><el-radio-button label="independent">独立文件</el-radio-button></el-radio-group></el-form-item><el-form-item label="选择仿真批次或离线上传的数据"><el-select v-model="datasetId" filterable><el-option v-for="d in replayDatasets" :key="d.id" :value="d.id" :label="datasetLabel(d)"/></el-select></el-form-item></template>
   <template v-else><el-alert title="实时采集操作流程" type="info" :closable="false" description="管理员先创建采集会话并复制令牌; MATLAB/Simulink 或其他采集程序通过 HTTP 上报;回到异常告警中心选择同一会话并打开实时检测。"/><el-form-item label="采集会话"><div class="session-row"><el-select v-model="sessionId" filterable placeholder="请选择已有会话"><el-option v-for="s in sessions" :key="s.id" :value="s.id" :label="`${s.name} / ${labels[s.state]} / ${s.sample_count} 条 / ${algorithmLabels[s.detection_algorithm]||'规则'}`"/></el-select><el-button @click="refreshSessions">刷新</el-button></div></el-form-item><template v-if="admin"><el-form-item label="新建本次采集"><div class="session-row"><el-input v-model="sessionName" maxlength="200" placeholder="本次试验名称,如:发动机热试车-2026-09-16"/></div></el-form-item><el-form-item label="实时检测算法"><el-select v-model="detectionAlgorithm"><el-option v-for="(label,key) in algorithmLabels" :key="key" :value="key" :label="label"/></el-select><span class="form-tip">算法按窗口执行；窗口未满时只保存数据，不生成判定。</span></el-form-item><el-form-item v-if="detectionAlgorithm!=='rules'" label="窗口 / 步长"><div class="session-row"><el-input-number v-model="algorithmWindow" :min="8" :max="1000"/><el-input-number v-model="algorithmStride" :min="1" :max="algorithmWindow"/></div></el-form-item><el-form-item v-if="detectionAlgorithm==='pca_iforest'" label="PCA 参数"><div class="session-row"><el-input-number v-model="pcaThreshold" :min="0" :max="10" :step="0.05"/><el-input-number v-model="pcaComponents" :min="1" :max="3"/></div></el-form-item><el-form-item label="噪声滤波"><div class="session-row"><el-select v-model="createFilterMethod"><el-option value="none" label="不滤波"/><el-option value="moving_average" label="移动平均"/><el-option value="median" label="中值滤波"/><el-option value="exponential" label="指数平滑"/></el-select><el-input-number v-model="createFilterWindow" :min="3" :max="101"/></div></el-form-item><el-form-item><el-button type="primary" :loading="creating" :disabled="!sessionName.trim()" @click="createSession">创建并获取连接参数</el-button></el-form-item></template><el-alert v-if="!admin" title="当前账号为查看用户,不能创建采集会话;请联系管理员创建并提供会话。" type="warning" :closable="false"/></template>
  </el-form><el-alert v-if="error" :title="error" type="error" :closable="false"/>
  <template #footer><el-button @click="selector=false">取消</el-button><el-button type="primary" :disabled="choice==='replay'?!datasetId:!sessionId" @click="selectSource">{{choice==='replay'?'载入,等待播放':'查看实时采集'}}</el-button></template>
 </el-dialog>
 <el-dialog v-model="connectionDialog" title="MATLAB 实时接入操作说明" width="min(960px,96vw)" top="4vh" :close-on-click-modal="false" class="matlab-dialog">
  <el-alert title="请先保存本页令牌" type="warning" :closable="false" show-icon>采集令牌只在创建会话时显示一次。关闭弹窗前,请至少复制第 1 步代码;令牌失效或丢失后需要重新创建会话。</el-alert>
  <div class="matlab-summary"><b>本次会话配置</b><span>{{algorithmLabels[connection?.detection_algorithm]||'基础规则（兼容模式）'}}</span><span v-if="connection?.detection_algorithm!=='rules'">窗口 {{connection?.algorithm_window_size}} 点</span><span v-if="connection?.detection_algorithm!=='rules'">步长 {{connection?.algorithm_stride}} 点</span><i>→</i><span>MATLAB 配置连接</span><i>→</i><span>批量发送遥测</span><i>→</i><span>平台算法检测</span></div>

  <section class="guide-step">
   <div class="step-number">1</div><div class="step-content"><h3>复制连接配置,在 MATLAB 命令窗口执行</h3><p>这段代码会让 MATLAB 选择本机离线包中的工具目录,并保存本次会话的接收地址和令牌,不包含开发电脑的固定路径。MATLAB 2012 及以上均可使用。发送函数通过 MATLAB 自带 Java HTTP 客户端工作,无需联网安装工具。</p><div class="code-head"><span>MATLAB · 连接配置</span><el-button size="small" type="primary" plain @click="copyCode(matlabSetupCode,'连接配置')">复制代码</el-button></div><pre>{{matlabSetupCode}}</pre></div>
  </section>
  <section class="guide-step">
   <div class="step-number">2</div><div class="step-content"><h3>发送测试数据,确认连接成功</h3><p>先发送 1 条测试数据确认令牌和字段格式。若选择了算法模式，单条数据只会被保存；累计达到窗口长度（{{connection?.algorithm_window_size||'规则模式不要求'}}）后，平台才生成算法结果。</p><div class="code-head"><span>MATLAB · 连通测试</span><el-button size="small" type="primary" plain @click="copyCode(matlabTestCode,'测试代码')">复制代码</el-button></div><pre>{{matlabTestCode}}</pre></div>
  </section>
  <section class="guide-step">
   <div class="step-number">3</div><div class="step-content"><h3>在平台开启实时检测</h3><p>回到网页，进入“状态监测 → 异常告警中心”，选择同一会话并启用实时检测。算法模式必须连续发送不少于窗口长度的数据；结果在“算法窗口诊断结果”中查看，固定规则告警在下方单独显示。</p></div>
  </section>
  <section class="guide-step"><div class="step-number">4</div><div class="step-content"><h3>运行实时仿真或发送实际信号</h3><p>请在 MATLAB/Simulink 中将本次会话的实际信号组成 struct 后连续上报。算法模式需达到窗口长度，规则模式可按单点规则判定。</p><div class="code-head"><span>MATLAB · 实时故障演示</span><el-button size="small" type="primary" plain @click="copyCode(matlabDemoCode,'演示代码')">复制代码</el-button></div><pre>{{matlabDemoCode}}</pre></div></section>
  <el-collapse class="advanced"><el-collapse-item title="接入自己的 MATLAB / Simulink 仿真(可选)"><p>在采样循环或 Simulink 回调中，将实际变量组成 struct 后发送。time 必须严格递增，字段名在同一会话内保持一致。算法模式建议缓存 {{connection?.algorithm_window_size||30}} 个点后批量发送，避免每个求解步都发 HTTP 请求。</p><div class="code-head"><span>MATLAB · 自定义仿真调用模板</span><el-button size="small" type="primary" plain @click="copyCode(connectionCode,'调用模板')">复制代码</el-button></div><pre>{{connectionCode}}</pre></el-collapse-item><el-collapse-item title="连接失败时检查"><ul><li>MATLAB 和平台在同一台电脑:地址保留 127.0.0.1。</li><li>MATLAB 在另一台电脑:把 127.0.0.1 改为平台电脑的局域网 IP,并确保 8000 端口可访问。</li><li>提示函数未定义:确认已执行第 1 步 addpath,并运行 <code>which phm_send_telemetry</code>。</li><li>提示令牌无效:该令牌可能复制不完整,请在平台重新创建采集会话。</li><li>算法结果为空:检查字段是否满足算法要求，并确认已发送达到窗口长度的数据。</li><li>重新从 time=0 开始仿真:请新建会话,旧会话不允许时间倒退。</li></ul></el-collapse-item></el-collapse>
  <template #footer><el-button @click="copyAllMatlab">复制全部 MATLAB 代码</el-button><el-button type="primary" @click="connectionDialog=false">我已保存,关闭</el-button></template>
 </el-dialog>
</div>
</template>
<script setup>
import {ref,shallowRef,computed,markRaw,watch,onMounted,onUnmounted} from 'vue'
import {ElMessage,ElMessageBox} from 'element-plus'
import {useRouter,useRoute} from 'vue-router'
import ReportChart from '../components/ReportChart.vue'
import { isSelectableDataset,datasetLabel } from '../utils/datasetVisibility.js'
import { numericValue, filterSeries, timeExtent, samplePeriod } from '../utils/telemetrySeries.mjs'
const router=useRouter(), datasets=ref([]),sessions=ref([]),datasetId=ref(null),sessionId=ref(null),admin=ref(false),sessionName=ref(''),creating=ref(false),detectionAlgorithm=ref('rules'),algorithmWindow=ref(30),algorithmStride=ref(10),pcaThreshold=ref(0.55),pcaComponents=ref(3),createFilterMethod=ref('none'),createFilterWindow=ref(5),filterMethod=ref('none'),filterWindow=ref(5),activeAlgorithm=ref('rules'),activeWindow=ref(30),activeStride=ref(10),anomalySignals=ref(new Set()),LIVE_SOURCE_KEY='phm-live-source'
const algorithmLabels={rules:'基础规则（兼容模式）',hier14:'Hier14 分层诊断',msfg_teams_rt:'MSFG + TEAMS-RT',pca_iforest:'PCA-iForest',ims:'IMS 多参数异常检测'}
const selector=ref(true),choice=ref('replay'),mode=ref(''),id=ref(null),name=ref(''),rows=shallowRef([]),columns=ref([]),signal=ref(''),playing=ref(false),ended=ref(false),busy=ref(false),speed=ref(1),error=ref(''),total=ref(0),received=ref(null),state=ref('waiting')
const connection=ref(null),connectionDialog=ref(false)
const route=useRoute(),sourceId=ref(''),replayScope=ref('merged'),replayMetadata=ref({}),replaySignalLabels=ref({})
const focusedSignal=ref(''),compareFilter=ref(false),comparisonMethod=ref('moving_average'),comparisonWindow=ref(9)
const seekPosition=ref(0),seeking=ref(false)
const activeDataset=computed(()=>datasets.value.find(dataset=>dataset.id===id.value))
const replayDatasets=computed(()=>datasets.value.filter(dataset=>replayScope.value==='merged'?dataset.batch_role==='merged':!dataset.batch_role))
let timer,generation=0,offset=0,cursor=0,buffer=[],pos=0,more=true,shown=0,replayClock=null,lastTick=0,requestController=null
const labels={waiting:'等待数据',live:'正在接收',stale:'超过 5 秒未收到数据',closed:'采集已结束'},signalLabels={time:'时间',timestamp:'时间戳',pressure:'压力',temperature:'温度',bus_voltage:'母线电压',battery_capacity:'电池容量',attitude_error:'姿态误差',control_error:'控制误差',current:'电流',voltage:'电压',HI_norm:'健康指数'}
const status=computed(()=>error.value?'读取失败':mode.value==='live'?labels[state.value]:ended.value?'回放结束':playing.value?'正在回放':total.value?'已暂停':'未播放')
const numeric=numericValue
const displayValue=value=>numeric(value)===null?'—':Number(numeric(value).toPrecision(6))
const columnName=k=>k.replace(/[\s_-]+/g,'').toLowerCase()
const timeKey=computed(()=>replayMetadata.value.time_column||columns.value.find(k=>['time','timestamp','t','时间','时间戳'].includes(columnName(k))||/^(time|timestamp|t|时间|时间戳)\s*[(（\[]/i.test(k)))
const signals=computed(()=>columns.value.filter(k=>k!==timeKey.value&&columnName(k)!=='faultflag'&&rows.value.some(r=>numeric(r[k])!==null)))
const visibleSignals=computed(()=>focusedSignal.value?signals.value.filter(key=>key===focusedSignal.value):signals.value)
const visibleColumns=computed(()=>focusedSignal.value?[timeKey.value,focusedSignal.value].filter(Boolean):columns.value)
const currentTime=computed(()=>rows.value.length&&timeKey.value?numeric(rows.value.at(-1)[timeKey.value]):null)
const timeUnit=computed(()=>/[(（\[]\s*ms\s*[)）\]]/i.test(timeKey.value||'')?'ms':'s')
const replayProgress=computed(()=>replayMetadata.value.total_rows?Math.min(100,total.value/replayMetadata.value.total_rows*100):0)
watch(replayProgress,value=>{if(!seeking.value)seekPosition.value=value})
const signalLabel=key=>replaySignalLabels.value[key]||signalLabels[key]||key
const chartOptions=computed(()=>Object.fromEntries(visibleSignals.value.map(key=>[key,markRaw(signalChart(key))])))
function signalChart(key){
 const points=rows.value.map((row,index)=>[timeKey.value?numeric(row[timeKey.value]):shown-rows.value.length+index,numeric(row[key])])
 const period=samplePeriod(points)
 const withGaps=data=>data.flatMap((point,index)=>index&&period&&point[0]-data[index-1][0]>5*period?[[data[index-1][0]+period,null],point]:[point])
 const color=anomalySignals.value.has(key)?'#f0445e':'#2878c7'
 const series=[{id:'original',name:compareFilter.value?'原始数据':signalLabel(key),type:'line',showSymbol:points.length<2,symbolSize:7,smooth:false,connectNulls:false,lineStyle:{color,width:2},itemStyle:{color},data:withGaps(points)}]
 if(compareFilter.value)series.push({id:'filtered',name:`滤波对比 · ${{moving_average:'移动平均',median:'中值滤波',exponential:'指数平滑'}[comparisonMethod.value]}`,type:'line',showSymbol:false,connectNulls:false,lineStyle:{color:'#e08a19',width:2.5},itemStyle:{color:'#e08a19'},data:withGaps(filterSeries(points,comparisonMethod.value,comparisonWindow.value))})
 return {tooltip:{trigger:'axis'},legend:compareFilter.value?{top:4,textStyle:{fontSize:14}}:undefined,grid:{containLabel:true,left:28,right:28,bottom:68,top:compareFilter.value?46:30},xAxis:{type:'value',scale:true,...timeExtent(points),name:timeKey.value?`时间 (${timeUnit.value})`:'样本序号',nameLocation:'middle',nameGap:30,axisLabel:{fontSize:14,formatter:value=>Number(value.toFixed(3))}},yAxis:{type:'value',scale:true,axisLabel:{fontSize:14}},dataZoom:[{type:'inside',filterMode:'none'},{type:'slider',height:18,bottom:8,filterMode:'none'}],series}
}
function goAlarm(key){router.push(mode.value==='replay'?{path:'/fault-diagnosis',query:{dataset_id:id.value,...(sourceId.value?{source_id:sourceId.value}:{}),signal:key}}:{path:'/alarms',query:{session_id:sessionId.value,signal:key}})}
const ingestUrl=computed(()=>connection.value?new URL(connection.value.ingest_path,location.origin).href:'')
const matlabSetupCode=computed(()=>connection.value?`% 第一次使用时执行:选择本机离线包中的 integrations/matlab 文件夹\nmatlabToolsDir = uigetdir(pwd, '选择 phm_platform_offline/integrations/matlab 文件夹');\nif isequal(matlabToolsDir, 0)\n    error('PHM:MATLABPath', '未选择 MATLAB 工具目录');\nend\naddpath(matlabToolsDir);\naddpath(fullfile(matlabToolsDir, 'examples'));\n\n% 本次采集会话参数(请勿把 token 提交到代码仓库)\ningestUrl = '${ingestUrl.value}';\ntoken = '${connection.value.token}';\n\n% 检查发送函数是否可用\nassert(~isempty(which('phm_send_telemetry')), ...\n    '未找到 phm_send_telemetry.m,请确认选择的是 integrations/matlab 文件夹');\ndisp('MATLAB 接入配置完成');`:'')
const matlabTestCode=computed(()=>`% 发送 1 条正常测试数据（仅验证连接与字段格式）\ntestSample = struct( ...\n    'time', 0, ...\n    'pressure', 10.0, ...\n    'temperature', 25.0);\n\nresponse = phm_send_telemetry(ingestUrl, token, testSample);\ndisp(response);\n% 算法模式需要继续发送达到窗口长度的数据后才会产生诊断结果`)
const matlabDemoCode=computed(()=>`% 运行内置实时故障注入演示(默认约 2 分钟、241 条数据)\n% 0~3 秒发送正常数据,3 秒后注入压力下降故障\nfaultStartTime = 3.0;\nduration = 60.0;       % 仿真时长(秒),可改为 300 等更长时间\nsamplePeriod = 0.25;   % 采样周期(秒),越小数据越密集\nresponses = demo_realtime_fault_injection( ...\n    ingestUrl, token, faultStartTime, duration, samplePeriod);\n\ndisp('演示发送完成,请回到平台查看告警、诊断和健康评估结果');`)
const connectionCode=computed(()=>`% 放入你自己的 MATLAB / Simulink 采样循环或回调中\n% 字段名必须与本会话第一批数据保持一致，time 必须严格递增\nsamples = repmat(struct('time', 0, 'pressure', 0, 'temperature', 0), 1, 1);\nsamples(1).time = t;\nsamples(1).pressure = pressure;\nsamples(1).temperature = temperature;\nresponse = phm_send_telemetry(ingestUrl, token, samples);`)

async function api(url,body){const token=document.cookie.split('; ').find(x=>x.startsWith('csrftoken='))?.slice(10);const r=await fetch(url,{credentials:'include',...(body!==undefined?{method:'POST',headers:{'Content-Type':'application/json',...(token?{'X-CSRFToken':decodeURIComponent(token)}:{})},body:JSON.stringify(body)}:{})});const j=await r.json();if(!r.ok)throw Error(j.detail||j.error||`请求失败 ${r.status}`);return j}
async function choices(){datasets.value=(await api('/api/v1/datasets/')).filter(isSelectableDataset);if(!datasets.value.some(item=>item.id===datasetId.value))datasetId.value=null;await refreshSessions()}
async function refreshSessions(){sessions.value=await api('/api/v1/phm/telemetry/sessions/');if(!sessionId.value&&sessions.value.length)sessionId.value=sessions.value[0].id}
async function openSelector(){selector.value=true;try{await choices()}catch(e){error.value=e.message}}
function reset(){clearTimeout(timer);generation++;requestController?.abort();rows.value=[];columns.value=[];replayMetadata.value={};replaySignalLabels.value={};anomalySignals.value=new Set();signal.value='';focusedSignal.value='';playing.value=false;ended.value=false;busy.value=false;error.value='';offset=0;cursor=0;buffer=[];pos=0;more=true;total.value=0;shown=0;received.value=null;state.value='waiting';replayClock=null;lastTick=0}
function persistLiveSource(){if(mode.value==='live'&&id.value)localStorage.setItem(LIVE_SOURCE_KEY,JSON.stringify({id:id.value,name:name.value,active:true}))}
function selectSource(){reset();sourceId.value='';mode.value=choice.value;id.value=mode.value==='replay'?datasetId.value:sessionId.value;name.value=(mode.value==='replay'?datasets.value:sessions.value).find(x=>x.id===id.value)?.name||'';selector.value=false;if(mode.value==='live'){persistLiveSource();poll(generation)}}
function append(batch){shown+=batch.length;rows.value=[...rows.value,...batch].slice(-1000);if(!signals.value.includes(signal.value))signal.value=signals.value[0]||''}
async function loadReplayPage(g){
 requestController=new AbortController()
 const response=await fetch(`/api/v1/datasets/${id.value}/samples/?offset=${offset}&limit=1000${sourceId.value?'&source_id='+encodeURIComponent(sourceId.value):''}`,{credentials:'include',signal:requestController.signal})
 const data=await response.json()
 if(!response.ok)throw Error(data.detail||'回放数据加载失败')
 if(g!==generation)return false
 columns.value=data.columns;replayMetadata.value=data;replaySignalLabels.value=data.signal_labels||{};buffer=data.rows;pos=0;offset=data.next_offset;more=data.has_more
 return true
}
const replayTime=row=>timeKey.value?numeric(row?.[timeKey.value]):null
async function step(g){
 if(g!==generation||!playing.value)return
 busy.value=true
 try{
  if(pos>=buffer.length&&more&&!await loadReplayPage(g))return
  if(g!==generation||!playing.value)return
  const now=performance.now(),elapsed=lastTick?Math.min((now-lastTick)/1000,1):0;lastTick=now
  if(replayClock===null){
   const initial=buffer.slice(pos,pos+30);pos+=initial.length;append(initial);total.value+=initial.length
   replayClock=replayTime(initial.at(-1))??total.value
  }else{
   replayClock+=elapsed*speed.value*(timeUnit.value==='ms'?1000:1)
   const batch=[]
   while(batch.length<500&&pos<buffer.length){
    const next=replayTime(buffer[pos])??total.value+batch.length
    if(next>replayClock)break
    batch.push(buffer[pos++])
   }
   if(g!==generation||!playing.value)return
   if(batch.length){append(batch);total.value+=batch.length}
  }
  if(pos>=buffer.length&&!more){ended.value=true;playing.value=false;return}
  if(playing.value)timer=setTimeout(()=>step(g),400)
 }catch(e){if(g===generation&&e.name!=='AbortError'){error.value=e.message;playing.value=false}}
 finally{if(g===generation)busy.value=false}
}
function toggle(){clearTimeout(timer);playing.value=!playing.value;if(playing.value){error.value='';lastTick=performance.now();step(generation)}}
function restartReplay(){const focus=focusedSignal.value;reset();focusedSignal.value=focus;playing.value=true;step(generation)}
function seekReplay(percent){
 seeking.value=false
 const count=replayMetadata.value.total_rows;if(!count)return
 const metadata=replayMetadata.value,labels=replaySignalLabels.value,focus=focusedSignal.value,wasPlaying=playing.value
 reset();replayMetadata.value=metadata;replaySignalLabels.value=labels;focusedSignal.value=focus
 offset=Math.min(count-1,Math.floor(percent/100*count));total.value=offset;shown=offset
 playing.value=true
 const g=generation
 step(g).then(()=>{if(g===generation&&!wasPlaying){clearTimeout(timer);playing.value=false}})
}
async function poll(g){try{const j=await api(`/api/v1/phm/telemetry/sessions/${id.value}/samples/?after=${cursor}&limit=500`);if(g!==generation)return;columns.value=j.columns;cursor=j.next_cursor;append(j.rows);total.value=j.sample_count;received.value=j.last_received_at;state.value=j.state;activeAlgorithm.value=j.detection_algorithm||'rules';activeWindow.value=j.algorithm_window_size||30;activeStride.value=j.algorithm_stride||10;filterMethod.value=j.filter_method||filterMethod.value;filterWindow.value=j.filter_window||filterWindow.value;const a=await api(`/api/v1/phm/telemetry/sessions/${id.value}/alarms/?after=0`);anomalySignals.value=new Set((a.results||[]).map(x=>x.signal).filter(x=>x!=='algorithm'));error.value='';if(j.has_more||j.state!=='closed')timer=setTimeout(()=>poll(g),j.has_more?30:1000)}catch(e){if(g===generation){error.value=e.message;timer=setTimeout(()=>poll(g),3000)}}}
async function updateFilter(){if(mode.value!=='live'||!id.value)return;try{const j=await api(`/api/v1/phm/telemetry/sessions/${id.value}/monitoring/`,{filter_method:filterMethod.value,filter_window:filterWindow.value});filterMethod.value=j.filter_method;filterWindow.value=j.filter_window}catch(e){error.value=e.message}}
async function createSession(){creating.value=true;try{connection.value=await api('/api/v1/phm/telemetry/sessions/',{name:sessionName.value,detection_algorithm:detectionAlgorithm.value,algorithm_window_size:algorithmWindow.value,algorithm_stride:algorithmStride.value,algorithm_parameters:{threshold:pcaThreshold.value,components:pcaComponents.value},filter_method:createFilterMethod.value,filter_window:createFilterWindow.value});sessionId.value=connection.value.id;connectionDialog.value=true;sessions.value=await api('/api/v1/phm/telemetry/sessions/');localStorage.setItem(LIVE_SOURCE_KEY,JSON.stringify({id:connection.value.id,name:sessionName.value,active:true}))}catch(e){error.value=e.message}finally{creating.value=false}}
async function closeSession(){try{await ElMessageBox.confirm('结束后本会话不再接收数据,仍可导出已采集的 CSV。','结束采集',{type:'warning'});await api(`/api/v1/phm/telemetry/sessions/${id.value}/close/`,{});localStorage.removeItem(LIVE_SOURCE_KEY);clearTimeout(timer);generation++;poll(generation)}catch(e){if(e!=='cancel'&&e!=='close')error.value=e.message}}
async function copyCode(code,label='代码'){try{await navigator.clipboard.writeText(code);ElMessage.success(`${label}已复制,可粘贴到 MATLAB 命令窗口执行`)}catch{ElMessage.error('自动复制失败,请手动选中代码复制')}}
async function copyAllMatlab(){const all=`%% 第 1 步:连接配置\n${matlabSetupCode.value}\n\n%% 第 2 步:连通测试\n${matlabTestCode.value}\n\n%% 第 4 步:实时演示\n${matlabDemoCode.value}`;await copyCode(all,'全部 MATLAB 代码')}
function download(){window.open(mode.value==='replay'?`/api/v1/datasets/${id.value}/download/${sourceId.value?'?source_id='+encodeURIComponent(sourceId.value):''}`:`/api/v1/phm/telemetry/sessions/${id.value}/export/`,'_blank')}
onMounted(async()=>{try{admin.value=(await api('/api/v1/permissions/profile/')).role==='admin';await choices();const requested=datasets.value.find(dataset=>String(dataset.id)===String(route.query.dataset_id));if(requested){choice.value='replay';datasetId.value=requested.id;replayScope.value=requested.batch_role==='merged'?'merged':'independent';selectSource();if(route.query.source_id){sourceId.value=String(route.query.source_id);const detail=await api(`/api/v1/datasets/${requested.id}/`);const source=detail.batch_info?.sources?.find(item=>item.source_id===sourceId.value);if(!source)throw Error('批次中的文件不存在');name.value+=' / '+source.name}return}const saved=JSON.parse(localStorage.getItem(LIVE_SOURCE_KEY)||'null');const found=saved?.active&&sessions.value.find(s=>s.id===saved.id&&s.state!=='closed');if(found){choice.value='live';sessionId.value=found.id;mode.value='live';id.value=found.id;name.value=found.name;selector.value=false;poll(generation)}else{localStorage.removeItem(LIVE_SOURCE_KEY);mode.value='';id.value=null;name.value='';rows.value=[];selector.value=true}}catch(e){error.value=e.message}})
onUnmounted(()=>{generation++;clearTimeout(timer);requestController?.abort()})
</script>
<style scoped>
.parameter-tools{display:grid;gap:18px;padding:20px;background:#fff;border:1px solid #dce5ef;border-radius:8px;margin:18px 0}.parameter-search,.comparison-controls{display:flex;align-items:center;gap:14px;flex-wrap:wrap}.parameter-search label{font-weight:600}.parameter-search .el-select{width:min(540px,100%)}.parameter-search>span,.comparison-controls>span{color:#60728a;font-size:14px}.comparison-controls .el-select{width:160px}.comparison-controls label{display:flex;align-items:center;gap:10px}.comparison-controls .el-input-number{width:135px}.multi-charts.single-chart{grid-template-columns:minmax(0,1fr)}.metrics.single-metric{grid-template-columns:1fr}.replay-progress{display:flex;align-items:center;gap:20px;margin:12px 4px}.replay-progress .el-slider{flex:1;min-width:100px}.replay-progress>span{white-space:nowrap;font-size:15px}.signal-head>div{display:flex;align-items:center;gap:10px;flex-shrink:0}.signal-head>b{font-size:16px;overflow-wrap:anywhere}.signal-card{cursor:default!important}.replay-status{font-size:16px}.telemetry :deep(.el-table){font-size:15px}
.telemetry{max-width:1400px;min-width:0}header,.toolbar,.chart-title,.session-row,.settings-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}header,.chart-title{justify-content:space-between}.toolbar{padding:16px 0;border-bottom:1px solid #dde4ed}.speed{width:120px}.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px;margin:24px 0}.metrics small,.metrics strong{display:block;overflow-wrap:anywhere}.metrics strong{font-size:24px;margin-top:8px}.alarm-value{color:#f0445e}.chart-title .el-select{width:260px}.el-form{margin-top:24px}.el-form .el-select{width:100%}.session-row .el-select,.session-row .el-input{flex:1;min-width:220px}.el-alert{margin:12px 0}.monitor-settings{margin:18px 0}.settings-row{justify-content:flex-start}.hint{color:#718096}.multi-charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(430px,1fr));gap:16px}.signal-card{border:1px solid #e1e9f2;border-radius:10px;padding:10px;background:#fff;cursor:pointer}.signal-card.signal-alarm{border:2px solid #f0445e}.signal-head{display:flex;justify-content:space-between;align-items:center;padding:4px 6px 8px}.matlab-summary{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:14px 16px;margin:16px 0;background:#f1f7ff;border:1px solid #cfe2ff;border-radius:6px;color:#315d8e}.matlab-summary span{background:#fff;padding:6px 10px;border-radius:4px}.matlab-summary i{font-style:normal;color:#409eff}.guide-step{display:grid;grid-template-columns:38px minmax(0,1fr);gap:14px;padding:18px 0;border-bottom:1px solid #e6ebf2}.step-number{width:32px;height:32px;display:grid;place-items:center;border-radius:50%;background:#1677ff;color:#fff;font-weight:700}.step-content h3{margin:4px 0 6px;color:#25364d}.step-content p{margin:0 0 12px}.code-head{display:flex;align-items:center;justify-content:space-between;padding:8px 10px;background:#e4ebf3;border-radius:6px 6px 0 0;color:#40556d;font-size:13px;font-weight:600}.advanced{margin-top:16px}.advanced ul{color:#627080;line-height:1.9}.advanced code{background:#edf2f7;padding:2px 5px;border-radius:3px}@media(max-width:700px){.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.multi-charts{grid-template-columns:1fr}.guide-step{grid-template-columns:1fr}.matlab-summary i{display:none}}
</style>




