<template>
  <div class="analysis-page">
    <h2>故障诊断分析</h2><el-alert v-if="sourceId" type="info" :closable="false" :title="`当前单独验证批次内文件：${sourceName||sourceId}`"><el-button link type="primary" @click="returnToBatch">返回整批检测</el-button></el-alert>
    <el-radio-group v-model="mode" @change="onModeChange"><el-radio-button label="single">单个诊断</el-radio-button><el-radio-button label="batch">批量诊断</el-radio-button></el-radio-group>
    <div class="controls"><el-select v-model="datasetScope"><el-option value="merged" label="整批数据"/><el-option value="independent" label="独立文件"/></el-select><el-select v-if="mode==='single'" v-model="id" filterable placeholder="选择批次或 CSV 数据集" @change="returnToBatch"><el-option v-for="d in availableDatasets" :key="d.id" :label="datasetLabel(d)" :value="d.id"/></el-select><el-select v-else v-model="batchIds" multiple collapse-tags filterable placeholder="批量诊断可多选数据集"><el-option v-for="d in availableDatasets" :key="`batch-${d.id}`" :label="datasetLabel(d)" :value="d.id"/></el-select><el-select v-model="algorithm" @change="onAlgorithmChange"><el-option v-for="item in algorithmOptions" :key="item.key" :label="item.name" :value="item.key"/></el-select><el-button v-if="mode==='single'" type="primary" :loading="loading" :disabled="!id||busy||!fieldsReady" @click="run">运行 {{algorithmName}}</el-button><el-button v-else type="success" :loading="batchLoading" :disabled="!batchIds.length||busy||!fieldsReady" @click="runBatch">批量诊断</el-button></div>
    <el-alert v-if="selectedAlgorithm?.source==='plugin'" type="info" :closable="false" :title="`${selectedAlgorithm.name} · 插件 ${selectedAlgorithm.version}`" :description="selectedAlgorithm.description||'本地安装的诊断算法'" />
    <section v-if="algorithm==='hier14'" class="adaptation-panel">
      <h3>输入适配与检测配置</h3>
      <el-form inline label-position="top">
        <el-form-item label="输入适配方式"><el-select v-model="inputMode"><el-option label="自动适配（推荐）" value="auto"/><el-option label="Hier14 固定模型（完整测点）" value="strict"/><el-option label="通用参数检测（单/多参数）" value="generic"/></el-select></el-form-item>
        <el-form-item label="时间戳列"><el-select v-model="timeColumn" clearable placeholder="自动识别" :loading="columnsLoading"><el-option v-for="c in inputColumns" :key="c" :label="c" :value="c"/></el-select></el-form-item>
        <el-form-item v-if="inputMode!=='strict'" label="检测参数（留空自动选数值列）"><el-select v-model="signalColumns" multiple collapse-tags clearable><el-option v-for="c in parameterColumns" :key="c" :label="c" :value="c"/></el-select></el-form-item>
      </el-form>
      <el-alert type="info" :closable="false" title="支持负数、非零起点时间戳，以及时间戳 + 一个或多个数值参数。" description="自动模式在完整测点可用时运行 Hier14；测点不足时运行通用滑窗偏离检测，显示参数异常，不输出 Hier14 的14类故障结论。初始参考段假定正常，工况变化也可能触发告警。"/>
      <el-form v-if="inputMode!=='strict'" inline label-position="top">
        <el-form-item label="检测窗口（采样点）"><el-input-number v-model="detectionConfig.window_size" :min="2" :max="1000" :precision="0"/></el-form-item>
        <el-form-item label="滑动步长（采样点）"><el-input-number v-model="detectionConfig.stride" :min="1" :max="detectionConfig.window_size" :precision="0"/></el-form-item>
        <el-form-item label="初始参考段比例"><el-input-number v-model="detectionConfig.baseline_fraction" :min="0.05" :max="0.5" :step="0.05" :precision="2"/></el-form-item>
        <el-form-item label="偏离阈值（稳健Z值）"><el-input-number v-model="detectionConfig.threshold" :min="0.5" :max="50" :step="0.5"/></el-form-item>
        <el-form-item label="中值滤波窗口（1为关闭）"><el-input-number v-model="detectionConfig.smoothing_window" :min="1" :max="51" :precision="0"/></el-form-item>
      </el-form>
      <details v-if="inputMode!=='generic'"><summary>Hier14 同义测点映射 · 无需补齐缺失字段</summary><p>仅将物理含义和单位一致的实际测点映射到模型字段。留空时匹配同名字段（忽略大小写、下划线）；不能用一路测点替代多个模型参数。批量模式只展示所选数据集的公共字段。</p><div class="mapping-grid"><label v-for="target in requiredColumns" :key="target"><span>{{target}}</span><el-select v-model="columnMapping[target]" clearable filterable placeholder="自动匹配同名字段"><el-option v-for="c in parameterColumns" :key="c" :label="c" :value="c"/></el-select></label></div></details>
      <p v-if="columnsLoading" role="status">正在读取所选数据的字段，完成后可开始诊断。</p>
      <p v-if="columnsError" class="batch-error">{{columnsError}}</p>
    </section>
    <el-form v-if="selectedAlgorithm?.source==='plugin'&&pluginFields.length" class="plugin-parameters" inline label-position="top"><el-form-item v-for="field in pluginFields" :key="field.name" :label="field.name"><el-select v-if="field.definition.enum" v-model="pluginParameters[field.name]"><el-option v-for="choice in field.definition.enum" :key="String(choice)" :label="String(choice)" :value="choice"/></el-select><el-switch v-else-if="field.definition.type==='boolean'" v-model="pluginParameters[field.name]"/><el-input-number v-else-if="field.definition.type==='number'||field.definition.type==='integer'" v-model="pluginParameters[field.name]" :min="field.definition.minimum" :max="field.definition.maximum" :precision="field.definition.type==='integer'?0:undefined"/><el-input v-else v-model="pluginParameters[field.name]"/></el-form-item></el-form>
    <el-alert v-if="mode==='batch'&&batchReport" type="info" :closable="false" :title="`批量诊断完成: 成功 ${batchReport.success}, 失败 ${batchReport.failed}`" />
    <el-card v-if="mode==='batch'&&batchReport" class="batch-results" shadow="never">
      <template #header><div class="batch-head"><b>批量诊断结果</b><span>点击“查看详情”可加载该数据集的全局诊断结果和证据</span></div></template>
      <el-table :data="batchRows" stripe row-key="dataset_id" highlight-current-row :current-row-key="activeDatasetId" @row-click="showBatchResult">
        <el-table-column label="数据集" min-width="190"><template #default="s">{{datasetName(s.row.dataset_id)}}</template></el-table-column>
        <el-table-column label="处理状态" width="100"><template #default="s"><el-tag :type="s.row.status==='success'?'success':'danger'">{{s.row.status==='success'?'成功':'失败'}}</el-tag></template></el-table-column>
        
        <el-table-column label="预测类别" min-width="170"><template #default="s">{{s.row.result?.aggregate_pred_name||s.row.result?.pred_name||'—'}}</template></el-table-column>
        
        <el-table-column label="数据质量" width="110"><template #default="s">{{s.row.result?.data_quality?.quality_status||'—'}}</template></el-table-column>
        <el-table-column label="操作" width="110"><template #default="s"><el-button v-if="s.row.status==='success'" link type="primary" @click.stop="showBatchResult(s.row)">查看详情</el-button><span v-else class="batch-error">{{s.row.error||'处理失败'}}</span></template></el-table-column>
      </el-table>
    </el-card>
    <h3 v-if="result">当前详情：{{datasetName(activeDatasetId)}}</h3>
    <el-alert v-if="selectedBatchError" type="error" :closable="false" :title="`${datasetName(activeDatasetId)}：${selectedBatchError}`" />
    <el-descriptions v-if="result&&selected" :column="2" border><el-descriptions-item label="数据来源">{{selected.source==='simulation'?'仿真':'离线上传'}}</el-descriptions-item><el-descriptions-item label="系统 / 部件">{{selected.system||'未记录'}} / {{selected.component||'未记录'}}</el-descriptions-item><el-descriptions-item label="PBS 单机产品">{{selected.structure_node_name||'未关联'}}</el-descriptions-item><el-descriptions-item label="故障标签(录入信息)">{{selected.fault_type||'未标注'}}</el-descriptions-item><el-descriptions-item label="注入时间(录入信息)">{{selected.injection_time??'未记录'}}</el-descriptions-item></el-descriptions>
    <el-alert v-if="result&&selected?.fault_type==='正常基线'" type="warning" :closable="false" title="此数据集标注为仿真正常基线" description="现有通用诊断算法可能对飞行工况变化产生误报。诊断结果仍按算法真实输出显示，使用前需完成测点映射和阈值标定。" />
    <el-alert v-if="error" title="诊断未完成,尚无模型结论" type="error" :closable="false" show-icon><p>{{failureReason}}</p><p>{{algorithm==='hier14'?'请检查时间戳、有效数值及输入适配方式；固定模型需要完整测点，单/多参数可选择自动适配或通用参数检测。':'请检查所选算法依赖与输入要求。'}} 数据集的故障标签不代表预测结果。</p><details><summary>技术详情</summary><pre>{{error}}</pre></details></el-alert>
    <el-empty v-if="!result&&!error&&!selectedBatchError&&!(mode==='batch'&&batchReport)" :description="mode==='batch'?'请选择批量结果中的一项查看详情':'尚无诊断结果'"/>
    <section v-if="result" class="diagnosis-results">
      <el-alert v-if="result.batch_alignment" type="info" :closable="false" :title="`合并数据 ${result.batch_alignment.original_rows} 点，含有效参数 ${result.batch_alignment.detection_rows} 点；各参数使用自身有效窗口，缺测部分不参与该参数检测。`"/>
      <el-descriptions v-if="result.input_adaptation" :column="2" border><el-descriptions-item label="实际输入参数">{{result.input_adaptation.input_signals?.join('、')||Object.values(result.input_adaptation.column_mapping||{}).join('、')}}</el-descriptions-item><el-descriptions-item label="原始时间范围（秒）">{{result.input_adaptation.time_range?.join(' ～ ')}}</el-descriptions-item><el-descriptions-item v-if="genericResult" label="初始参考段（秒）">{{result.input_adaptation.baseline_time_range?.join(' ～ ')}}</el-descriptions-item><el-descriptions-item v-if="genericResult" label="参考段样本数">{{result.input_adaptation.baseline_sample_count}}</el-descriptions-item><el-descriptions-item v-if="!genericResult" label="映射说明">{{result.input_adaptation.note}}</el-descriptions-item></el-descriptions>
      <div class="metrics"><div><small>全局诊断结果</small><strong>{{globalDiagnosis}}</strong></div><div><small>诊断窗口数</small><strong>{{result.n_windows}}</strong></div></div>
      <p>{{genericResult?'通用检测对参考段之后的实际采样进行滑窗分析，任一窗口超过配置阈值即提示参数偏离。未发现偏离仅表示相对于当前参考段未越限。':'全局诊断结果由算法对整段数据的诊断窗口进行聚合得到；模型概率不等同于经过校准的可靠性保证。'}}</p>
      <h3>窗口告警事件 · {{result.event_summary?.event_count||0}}</h3><el-table v-if="result.detected_events?.length" :data="result.detected_events" class="events-table" max-height="620" stripe><el-table-column prop="fault" label="故障/告警" min-width="180"/><el-table-column label="开始时间 (s)" min-width="145"><template #default="s">{{seconds(s.row.time_start)}}</template></el-table-column><el-table-column label="结束时间 (s)" min-width="145"><template #default="s">{{seconds(s.row.time_end)}}</template></el-table-column><el-table-column prop="window_count" label="窗口数" min-width="100"/><el-table-column :label="genericResult?'最高偏离分数':'最高置信度'" min-width="160"><template #default="s">{{genericResult?Number(s.row.max_score).toFixed(3):percent(s.row.max_confidence)}}</template></el-table-column><el-table-column v-if="genericResult" label="偏离参数" min-width="340"><template #default="s"><div class="event-signals">{{s.row.signals?.slice(0,3).join('、')}}</div><el-popover v-if="s.row.signals?.length>3" placement="left" :width="560" trigger="click"><template #reference><el-button link type="primary">查看全部 {{s.row.signals.length}} 个参数</el-button></template><div class="event-signal-list">{{s.row.signals.join('、')}}</div></el-popover></template></el-table-column></el-table><el-empty v-else description="未检测到窗口告警事件" :image-size="60"/>
      <el-descriptions v-if="result.data_quality" :column="3" border><el-descriptions-item label="时间字段">{{result.data_quality.time_column||'未提供'}}</el-descriptions-item><el-descriptions-item label="故障真值标签">{{result.data_quality.fault_flag_column||'无'}}（仅核对真值）</el-descriptions-item><el-descriptions-item label="数值参数列数">{{result.data_quality.numeric_parameter_columns?.length??0}}</el-descriptions-item><el-descriptions-item label="正常 / 故障采样点">{{result.data_quality.fault_label_summary?.counts?.['0']??0}} / {{result.data_quality.fault_label_summary?.counts?.['1']??0}}</el-descriptions-item><el-descriptions-item label="首次故障时间戳">{{result.data_quality.fault_label_summary?.first_fault_time??'无故障标签'}}</el-descriptions-item></el-descriptions>
      <h3>{{genericResult?'参数偏离趋势（秒）':'类别概率比较'}}</h3><ReportChart :key="`probability-${activeDatasetId}`" :option="genericResult?anomalyChart:probabilityChart"/>
      <h3 v-if="result.evidence?.length">诊断证据</h3><el-table v-if="result.evidence?.length" :data="result.evidence" stripe max-height="620"><el-table-column prop="signal" label="信号" min-width="220"/><el-table-column prop="test" label="测点" min-width="160"/><el-table-column prop="baseline" label="基准" min-width="150"/><el-table-column prop="latest" label="当前" min-width="150"/><el-table-column prop="z_score" label="偏离Z值" min-width="150"/><el-table-column prop="pca_loading" label="PCA贡献" min-width="150"/></el-table>
      <h3 v-if="result.d_matrix">MSFG 依赖矩阵</h3><div v-if="result.d_matrix" class="matrix"><table><thead><tr><th>故障 / 测点</th><th v-for="t in result.d_matrix.tests" :key="t">{{t}}</th></tr></thead><tbody><tr v-for="(f,i) in result.d_matrix.faults" :key="f"><th>{{f}}</th><td v-for="(v,j) in result.d_matrix.values[i]" :key="j" :class="{hit:v}">{{v}}</td></tr></tbody></table></div>
      <h3>运行依据</h3><el-descriptions :column="2" border><el-descriptions-item label="算法">{{result.algorithm||algorithmName}}</el-descriptions-item><el-descriptions-item label="窗口长度">{{result.seq_len}} 样本</el-descriptions-item><el-descriptions-item label="滑动步长">{{result.window_stride}} 样本</el-descriptions-item><el-descriptions-item label="运行模式">{{result.model_mode}}</el-descriptions-item></el-descriptions>
      <details><summary>原始模型输出</summary><pre>{{JSON.stringify(result,null,2)}}</pre></details>
    </section>
  </div>
</template>
<script setup>
import {ref,computed,onMounted,onBeforeUnmount,watch,nextTick} from 'vue'
import {useRoute} from 'vue-router'
import ReportChart from '../components/ReportChart.vue'
import {isSelectableDataset,datasetLabel} from '../utils/datasetVisibility.js'
const datasets=ref([]),id=ref(),batchIds=ref([]),mode=ref('single'),activeDatasetId=ref(null),result=ref(null),batchReport=ref(null),selectedBatchError=ref(''),error=ref(''),loading=ref(false),batchLoading=ref(false),algorithm=ref('hier14')
const route=useRoute(),sourceId=ref(''),sourceName=ref(''),datasetScope=ref('merged')
const availableDatasets=computed(()=>datasets.value.filter(dataset=>isSelectableDataset(dataset)&&(datasetScope.value==='merged'?dataset.batch_role==='merged':!dataset.batch_role)))
watch(datasetScope,()=>{sourceId.value='';sourceName.value='';id.value=undefined;batchIds.value=[];clear();batchReport.value=null})
const algorithmOptions=ref([{key:'hier14',name:'Hier14 层次时序诊断',source:'builtin'},{key:'msfg_teams_rt',name:'MSFG + TEAMS-RT 依赖诊断',source:'builtin'},{key:'pca_iforest',name:'PCA-iForest 偏离诊断',source:'builtin'}])
const selectedAlgorithm=computed(()=>algorithmOptions.value.find(x=>x.key===algorithm.value)),algorithmName=computed(()=>selectedAlgorithm.value?.name||algorithm.value)
const inputMode=ref('auto'),timeColumn=ref(''),signalColumns=ref([]),columnMapping=ref({}),requiredColumns=ref([]),inputColumns=ref([]),parameterColumns=ref([]),columnsLoading=ref(false),columnsError=ref('')
const detectionConfig=ref({window_size:30,stride:15,baseline_fraction:.2,threshold:3,smoothing_window:1})
const genericResult=computed(()=>result.value?.prediction_mode==='generic_anomaly')
const diagnosisParameters=()=>algorithm.value==='hier14'?{...detectionConfig.value,input_mode:inputMode.value,...(timeColumn.value?{time_column:timeColumn.value}:{}),...(signalColumns.value.length?{signal_columns:signalColumns.value}:{}),column_mapping:Object.fromEntries(Object.entries(columnMapping.value).filter(([,v])=>v))}:{}
let resultRevision=0,columnGeneration=0,columnController
const busy=computed(()=>loading.value||batchLoading.value)
const fieldsReady=computed(()=>algorithm.value!=='hier14'||!columnsLoading.value&&!columnsError.value)
async function loadColumns(){
  const generation=++columnGeneration
  columnController?.abort()
  const controller=new AbortController()
  columnController=controller
  columnsError.value='';columnsLoading.value=true
  const ids=mode.value==='single'?(id.value?[id.value]:[]):[...batchIds.value]
  const source=sourceId.value
  try{
    const responses=await Promise.all((ids.length?ids:[null]).map(async datasetId=>{
      const r=await fetch('/api/v1/fault-diagnosis/input-contract/'+(datasetId?`?dataset_id=${datasetId}${source?'&source_id='+encodeURIComponent(source):''}`:''),{credentials:'include',signal:controller.signal})
      const j=await r.json()
      if(!r.ok||!j.ok)throw Error(j.error||'字段读取失败')
      return j
    }))
    if(generation!==columnGeneration)return
    requiredColumns.value=responses[0].required_model_columns
    const common=key=>(responses[0][key]||[]).filter(c=>responses.every(r=>(r[key]||[]).includes(c)))
    inputColumns.value=common('columns');parameterColumns.value=common('parameter_columns')
    if(!inputColumns.value.includes(timeColumn.value))timeColumn.value=''
    const signals=signalColumns.value.filter(c=>parameterColumns.value.includes(c))
    const mapping=Object.fromEntries(Object.entries(columnMapping.value).filter(([,c])=>parameterColumns.value.includes(c)))
    if(JSON.stringify(signals)!==JSON.stringify(signalColumns.value))signalColumns.value=signals
    if(JSON.stringify(mapping)!==JSON.stringify(columnMapping.value))columnMapping.value=mapping
  }catch(e){
    if(generation===columnGeneration&&e.name!=='AbortError'){
      controller.abort();columnsError.value=e.message;inputColumns.value=[];parameterColumns.value=[]
    }
  }finally{if(generation===columnGeneration)columnsLoading.value=false}
}
watch(id,()=>{if(String(id.value)!==String(route.query.dataset_id)){sourceId.value='';sourceName.value=''}})
watch([id,batchIds,mode,sourceId],()=>{clear();batchReport.value=null;loadColumns()},{deep:true,immediate:true,flush:'sync'})
watch([inputMode,timeColumn,signalColumns,columnMapping,detectionConfig],()=>{clear();batchReport.value=null},{deep:true,flush:'sync'})
onBeforeUnmount(()=>{columnGeneration++;columnController?.abort();clear()})
const anomalyChart=computed(()=>({tooltip:{trigger:'axis'},grid:{containLabel:true},xAxis:{type:'value',name:'时间 (s)'},yAxis:{type:'value',name:'平均绝对稳健Z值'},series:[{name:'窗口偏离分数',type:'line',showSymbol:false,data:(result.value?.window_series||[]).map(w=>[w.time_end,w.anomaly_score]),markLine:{silent:true,data:[{yAxis:result.value?.anomaly_threshold,name:'偏离阈值'}]}}]}))
const pluginParameters=ref({}),pluginFields=computed(()=>Object.entries(selectedAlgorithm.value?.parameters||{}).map(([name,definition])=>({name,definition})))
const selected=computed(()=>datasets.value.find(d=>String(d.id)===String(activeDatasetId.value))),batchRows=computed(()=>batchReport.value?.results||[]),windows=computed(()=>result.value?.window_series||[])
const globalDiagnosis=computed(()=>result.value?.global_diagnosis||result.value?.aggregate_pred_name||result.value?.pred_name||'未提供')
const percent=v=>v==null?'未提供':(100*Number(v)).toFixed(1)+'%'
const seconds=v=>v==null?'未提供':Number(v).toFixed(3)
const datasetName=datasetId=>datasets.value.find(d=>String(d.id)===String(datasetId))?.name||`数据集 #${datasetId}`
const failureReason=computed(()=>/repo not found|不存在|Missing.*artifact/i.test(error.value)?'诊断运行依赖缺失,模型未执行。':/columns|rows|CSV/i.test(error.value)?'输入数据不符合模型要求。':'模型执行失败,请检查技术详情。')
const probabilityChart=computed(()=>{const p=result.value?.class_probs||[],a=result.value?.aggregate_class_probs||[];return {tooltip:{trigger:'axis'},legend:{data:['末窗口参考','全局诊断概率']},grid:{bottom:100,containLabel:true},xAxis:{type:'category',data:p.map(x=>x.name),axisLabel:{rotate:30}},yAxis:{type:'value',name:'概率 (%)',min:0,max:100},series:[{name:'末窗口参考',type:'bar',data:p.map(x=>x.prob*100),color:'#247bba'},{name:'全局诊断概率',type:'bar',data:p.map(x=>(a.find(y=>y.name===x.name)?.prob??0)*100),color:'#239477'}]}})
function clear(){resultRevision++;result.value=null;activeDatasetId.value=null;selectedBatchError.value='';error.value=''}
function returnToBatch(){sourceId.value='';sourceName.value='';clear()}
function onModeChange(){returnToBatch();batchReport.value=null}
function onAlgorithmChange(){const compatibleIds=new Set(availableDatasets.value.map(dataset=>String(dataset.id)));if(id.value!=null&&!compatibleIds.has(String(id.value)))id.value=undefined;batchIds.value=batchIds.value.filter(datasetId=>compatibleIds.has(String(datasetId)));clear();batchReport.value=null;pluginParameters.value=Object.fromEntries(pluginFields.value.map(({name,definition})=>[name,definition.default??(definition.type==='boolean'?false:definition.type==='string'?'':definition.minimum??0)]))}
function showBatchResult(row){activeDatasetId.value=row.dataset_id;result.value=row.status==='success'?row.result:null;selectedBatchError.value=row.status==='success'?'':row.error||'诊断失败';error.value=''}
const csrfHeaders=()=>{const token=document.cookie.split('; ').find(x=>x.startsWith('csrftoken='))?.slice(10);return token?{'X-CSRFToken':decodeURIComponent(token)}:{}}
onMounted(async()=>{try{const [datasetResponse,catalogResponse]=await Promise.all([fetch('/api/v1/datasets/',{credentials:'include'}),fetch('/api/v1/integrations/algorithm-assets/algorithms/?category=diagnosis',{credentials:'include'})]);if(!datasetResponse.ok)throw Error('数据集加载失败');datasets.value=await datasetResponse.json();const requested=datasets.value.find(dataset=>String(dataset.id)===String(route.query.dataset_id));if(requested){datasetScope.value=requested.batch_role==='merged'?'merged':'independent';await Promise.resolve();id.value=requested.id;if(route.query.source_id){sourceId.value=String(route.query.source_id);const detail=await (await fetch(`/api/v1/datasets/${requested.id}/`,{credentials:'include'})).json();sourceName.value=detail.batch_info?.sources?.find(source=>source.source_id===sourceId.value)?.name||''}await nextTick();await loadColumns();if(route.query.signal&&parameterColumns.value.includes(String(route.query.signal)))signalColumns.value=[String(route.query.signal)]}if(catalogResponse.ok){const catalog=await catalogResponse.json();if(catalog.ok&&catalog.results?.length)algorithmOptions.value=catalog.results}}catch(e){error.value=e.message}})
async function run(){if(mode.value!=='single'||!id.value||busy.value||!fieldsReady.value)return;clear();loading.value=true;const datasetId=id.value,algorithmKey=algorithm.value,revision=resultRevision;try{const plugin=selectedAlgorithm.value?.source==='plugin';if(plugin&&sourceId.value)throw Error('批次内部文件请使用内置检测算法');const url=plugin?`/api/v1/integrations/algorithm-assets/algorithms/${algorithmKey}/run/`:'/api/v1/fault-diagnosis/predict/';const body=plugin?{dataset_id:datasetId,parameters:pluginParameters.value}:{dataset_id:datasetId,...(sourceId.value?{source_id:sourceId.value}:{}),algorithm:algorithmKey,parameters:diagnosisParameters()};const r=await fetch(url,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json',...csrfHeaders()},body:JSON.stringify(body)});const j=await r.json();if(!r.ok||!j.ok)throw Error(j.error||'诊断失败');if(revision!==resultRevision||mode.value!=='single'||algorithm.value!==algorithmKey||id.value!==datasetId)return;activeDatasetId.value=datasetId;result.value=j.result}catch(e){if(revision===resultRevision&&mode.value==='single'&&algorithm.value===algorithmKey&&id.value===datasetId)error.value=e.message}finally{loading.value=false}}
async function runBatch(){if(mode.value!=='batch'||!batchIds.value.length||busy.value||!fieldsReady.value)return;clear();batchLoading.value=true;batchReport.value=null;const algorithmKey=algorithm.value,revision=resultRevision;try{const plugin=selectedAlgorithm.value?.source==='plugin';const url=plugin?`/api/v1/integrations/algorithm-assets/algorithms/${algorithmKey}/batch-run/`:'/api/v1/fault-diagnosis/batch-predict/';const body=plugin?{dataset_ids:batchIds.value,parameters:pluginParameters.value}:{dataset_ids:batchIds.value,algorithm:algorithmKey,parameters:diagnosisParameters()};const r=await fetch(url,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json',...csrfHeaders()},body:JSON.stringify(body)});const j=await r.json();if(!r.ok||!j.ok)throw Error(j.error||'批量诊断失败');if(revision!==resultRevision||mode.value!=='batch'||algorithm.value!==algorithmKey)return;batchReport.value=j;const first=j.results?.find(item=>item.status==='success')||j.results?.[0];if(first)showBatchResult(first)}catch(e){if(revision===resultRevision&&mode.value==='batch'&&algorithm.value===algorithmKey)error.value=e.message}finally{batchLoading.value=false}}
</script>
<style scoped>
.analysis-page{font-size:16px}.diagnosis-results{font-size:16px}.analysis-page :deep(.el-table){font-size:16px;--el-table-header-text-color:#34465c}.analysis-page :deep(.el-table .cell){line-height:1.7;padding:10px 12px;word-break:normal;overflow-wrap:anywhere}.analysis-page :deep(.el-descriptions__label),.analysis-page :deep(.el-descriptions__content){font-size:16px!important;line-height:1.8!important}.analysis-page :deep(.el-alert__title){font-size:16px;line-height:1.7}.event-signals{max-width:100%;line-height:1.8}.event-signal-list{font-size:16px;line-height:1.9;max-height:340px;overflow:auto;overflow-wrap:anywhere}.diagnosis-results h3{font-size:20px}.diagnosis-results pre{font-size:15px}
.adaptation-panel{padding:16px;margin:16px 0;background:#f6f9fc;border:1px solid #dce4ec;border-radius:6px}.adaptation-panel h3{margin-top:0}.adaptation-panel .el-form{margin-top:16px}.adaptation-panel .el-select{width:260px;max-width:100%}.mapping-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}.mapping-grid label{display:flex;align-items:center;gap:8px;min-width:0}.mapping-grid label>span{width:55px;flex-shrink:0}.mapping-grid .el-select{flex:1;min-width:0}.analysis-page{max-width:1250px;min-width:0;color:#253448}.controls{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}.controls .el-select{width:360px;max-width:100%}.plugin-parameters{margin:16px 0;padding:12px;background:#f6f9fc}.plugin-parameters .el-form-item{margin-right:16px}.plugin-parameters .el-select,.plugin-parameters .el-input{width:190px}.batch-results{margin-top:20px}.batch-head{display:flex;gap:16px;align-items:center}.batch-head span{font-size:13px;color:#718198;font-weight:normal}.batch-error{color:#c45656;font-size:12px}.metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));border-block:1px solid #dce4ec;margin:24px 0;padding:24px 0;gap:20px}.metrics small,.metrics strong{display:block}.metrics strong{font-size:22px;margin-top:10px;overflow-wrap:anywhere}.el-alert{margin-top:20px}h3{font-size:17px;margin-top:28px}p{line-height:1.7}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:400px;overflow:auto}details{margin:20px 0}.el-pagination{margin:16px 0}@media(max-width:800px){.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}}
.matrix{overflow:auto;margin:12px 0 22px}.matrix table{border-collapse:collapse;min-width:760px;font-size:12px}.matrix th,.matrix td{border:1px solid #d9e2ec;padding:8px;text-align:center}.matrix th{background:#f5f8fc}.matrix td.hit{background:#ffe7e7;color:#c43838;font-weight:700}</style>
