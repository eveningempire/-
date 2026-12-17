<template>
  <div class="page">
    <h2>数据集构建和管理</h2>
    <section v-if="isAdmin" class="upload-panel">
    <el-radio-group v-model="uploadMode" class="upload-tabs" :disabled="uploading"><el-radio-button value="single">单个文件导入</el-radio-button><el-radio-button value="folder">同批次文件夹导入</el-radio-button></el-radio-group>
    <el-form :model="form" :disabled="uploading" inline @submit.prevent="submitUpload">
      <el-form-item label="名称"><el-input v-model="form.name" maxlength="200" :placeholder="uploadMode==='folder'?'默认使用文件夹名称':'默认使用文件名称'" /></el-form-item>
      <el-form-item label="故障类型"><el-input v-model="form.fault_type" maxlength="100" /></el-form-item>
      <el-form-item label="系统"><el-input v-model="form.system" maxlength="100" /></el-form-item>
      <el-form-item label="PBS 单机产品"><el-select v-model="form.structure_node_id" clearable filterable placeholder="选填：关联结构树节点"><el-option v-for="node in products" :key="node.id" :label="`${node.pbs_code} · ${node.name}`" :value="node.id"/></el-select></el-form-item>
      <el-form-item v-if="uploadMode==='single'" label="选择文件"><input ref="singleInput" type="file" accept=".csv,.txt,.data,.json,.jsonl,.ndjson,.xlsx" :disabled="uploading" @change="singleFile=$event.target.files[0]" /></el-form-item>
      <el-form-item v-else label="选择同批次文件夹"><input ref="folderInput" type="file" webkitdirectory :disabled="uploading" @change="selectFolder" /></el-form-item>
      <el-form-item><el-button type="primary" :disabled="uploadMode==='single'?!singleFile:!folderFiles.length" :loading="uploading" @click="submitUpload">{{uploadMode==='single'?'导入文件':'导入文件夹'}}</el-button></el-form-item>
    </el-form>
    <div class="cleaning-settings">
      <el-switch v-model="cleaning.enabled" active-text="上传时过滤并按时间排序" :disabled="uploading" />
      <template v-if="cleaning.enabled">
        <el-select v-model="cleaning.hex_policy" :disabled="uploading" aria-label="十六进制处理规则"><el-option label="含 0x/0X：整文件排除（甲方规则）" value="exclude_file"/><el-option label="仅过滤含十六进制的行" value="exclude_rows"/></el-select>
        <span>至少有效采样</span><el-select v-model="cleaning.minimum_rows" :disabled="uploading" aria-label="最少有效采样数"><el-option :value="3" label="3 行（甲方规则）"/><el-option :value="8" label="8 行（通用检测最低要求）"/><el-option :value="2" label="2 行（仅合并与查看）"/></el-select>
      </template>
    </div>
    <p v-if="cleaning.enabled" class="dataset-help">TXT、DATA、CSV：过滤无效行后，将整行参数随时间排序；相同重复行保留一条，同一时刻不同值的整组排除。保留原始文件，上传完成可查看清洗报告。仅适用于同一次采集，时间重置的多段数据请先分段上传。</p>
    <p class="dataset-help">{{uploadMode==='single'?'单个文件导入后直接显示在下方“独立文件”列表。':'选择文件夹后合并为一条数据记录，各测点可有不同的时间范围。'}}<span v-if="uploadMode==='folder'&&folderFiles.length"> 已选择 {{folderName}}，共 {{folderFiles.length}} 个数据文件。</span></p>
    <div v-if="uploading" class="upload-progress" role="status" aria-live="polite">
      <el-progress :percentage="uploadPercent" :show-text="false" :indeterminate="uploadStage==='processing'"/>
      <p>{{uploadStage==='processing'?(uploadMode==='folder'?`文件已上传，正在校验并对齐 ${uploadFileCount} 个文件，完成后自动加入下方列表`:'文件已上传，正在保存数据'):`正在上传文件 ${uploadPercent}%`}} · 已用 {{uploadSeconds}} 秒</p>
    </div>
    <el-alert v-if="uploadError" type="error" :closable="false" :title="uploadError"/>
    <el-button v-if="lastCleaningReports.length" link type="primary" @click="showLastCleaning">查看本次排除清单</el-button>
    </section>
    <el-radio-group v-model="displayMode" class="dataset-tabs"><el-radio-button value="merged">整批数据</el-radio-button><el-radio-button value="independent">独立文件</el-radio-button></el-radio-group>
    <el-card shadow="never" class="filters">
      <el-form :model="filters" inline @submit.prevent="search">
        <el-form-item label="关键字"><el-input v-model="filters.q" clearable placeholder="文件名" @keyup.enter="search" /></el-form-item>
        <el-form-item label="来源"><el-input v-model="filters.source" clearable placeholder="如 offline" /></el-form-item>
        <el-form-item label="系统"><el-input v-model="filters.system" clearable /></el-form-item>
        <el-form-item label="故障类型"><el-input v-model="filters.fault_type" clearable /></el-form-item>

        <el-form-item><el-button type="primary" @click="search">查询</el-button><el-button @click="resetFilters">清空</el-button></el-form-item>
      </el-form>
    </el-card>
    <div class="selection-toolbar"><span>当前筛选结果 {{ visibleRows.length }} 条</span></div>
    <el-dialog v-model="cleaningDialog" title="上传清洗报告" width="min(1180px,96vw)">
      <p>{{cleaningSummaryText}}</p>
      <p>过滤后的数值参与合并、回放和检测；原始文件保持上传时的内容，排除文件未参与计算。</p>
      <el-button @click="downloadCleaningReport">下载报告 JSON</el-button>
      <el-table :data="cleaningReport.files||[]" height="470" stripe>
        <el-table-column prop="file_name" label="文件" min-width="180"/>
        <el-table-column label="处理" width="100"><template #default="s">{{s.row.status==='excluded'?'已排除':s.row.status==='unchanged'?'未清洗':'已清洗'}}</template></el-table-column>
        <el-table-column prop="output_rows" label="保留行" width="90"/>
        <el-table-column prop="removed_rows" label="过滤行" width="90"/>
        <el-table-column label="排序" width="80"><template #default="s">{{s.row.reordered?'已排序':'—'}}</template></el-table-column>
        <el-table-column prop="reason" label="说明" min-width="270"/>
        <el-table-column label="原始文件" width="120"><template #default="s"><el-button v-if="s.row.has_original&&s.row.source_id" link type="primary" @click="downloadOriginal(cleaningDatasetId,s.row.source_id)">下载原文件</el-button></template></el-table-column>
      </el-table>
    </el-dialog>
    <el-table :data="visibleRows" row-key="id" v-loading="loading">
      <el-table-column prop="name" label="名称" min-width="210" /><el-table-column label="数据类型" min-width="180"><template #default="s"><el-tag :type="s.row.batch_info?.stale?'warning':'info'">{{s.row.batch_info?.stale?'已保存，待更新合并':s.row.batch_role==='merged'?`整批数据 · ${s.row.batch_info.source_count} 个文件`:'独立文件'}}</el-tag></template></el-table-column><el-table-column prop="source" label="来源" width="100" /><el-table-column prop="fault_type" label="故障类型" min-width="140" /><el-table-column prop="system" label="系统" min-width="110" /><el-table-column label="PBS 关联" min-width="170"><template #default="s">{{s.row.structure_node_name||'未关联'}}</template></el-table-column>
      <el-table-column label="操作" min-width="560"><template #default="s"><el-button link type="primary" @click="previewDataset(s.row)">查看数据</el-button><el-button v-if="s.row.batch_info?.import_summary" link type="primary" @click="openCleaning(s.row)">清洗报告</el-button><el-button v-if="s.row.has_original_upload" link type="primary" @click="downloadOriginal(s.row.id)">原文件</el-button><el-button link type="primary" :disabled="s.row.batch_info?.stale" @click="router.push({path:'/telemetry',query:{dataset_id:s.row.id}})">回放</el-button><el-button link type="primary" :disabled="s.row.batch_info?.stale" @click="router.push({path:'/fault-diagnosis',query:{dataset_id:s.row.id}})">检测</el-button><el-button link type="primary" @click="download(s.row)">下载 CSV</el-button><el-button v-if="isAdmin&&s.row.batch_key" link :loading="rebuilding===s.row.batch_key" @click="rebuild(s.row)">重新合并</el-button><el-button v-if="isAdmin" link @click="openRename(s.row)">更改名称</el-button><el-button v-if="isAdmin" link @click="openLink(s.row)">关联 PBS</el-button><el-button v-if="isAdmin" link type="danger" @click="remove(s.row)">删除</el-button></template></el-table-column>
    </el-table>
    <el-dialog v-model="previewDialog" :title="previewData?.name||'数据预览'" width="min(1100px,94vw)"><div v-loading="previewLoading"><template v-if="previewData"><template v-if="previewData.batch_role==='merged'"><p><b>{{previewData.name}}</b> · 共 {{previewData.batch_info?.source_count}} 个文件，数据集只保存本批次一条记录。</p><p class="dataset-help">{{previewData.batch_info?.alignment_note}}</p><el-table :data="previewData.batch_info?.sources||[]" height="280" row-key="source_id"><el-table-column prop="name" label="批次内文件" min-width="220"/><el-table-column prop="row_count" label="原始采样数" width="120"/><el-table-column label="时间范围" min-width="160"><template #default="s">{{s.row.time_start}} ～ {{s.row.time_end}}</template></el-table-column><el-table-column label="单独验证" width="300"><template #default="s"><el-button link type="primary" @click="previewSource(s.row)">查看数值</el-button><el-button link type="primary" @click="openSource(s.row,'/telemetry')">回放</el-button><el-button link type="primary" @click="openSource(s.row,'/fault-diagnosis')">检测</el-button><el-button link @click="downloadSource(s.row)">下载</el-button></template></el-table-column></el-table><p><b>{{sourcePreview?'当前查看：'+sourcePreview.name:'整批合并数值'}}</b><el-button v-if="sourcePreview" link type="primary" @click="sourcePreview=null">返回整批数值</el-button></p></template><el-descriptions border :column="2"><el-descriptions-item label="时间字段">{{currentPreview.quality?.time_column||'未识别'}}</el-descriptions-item><el-descriptions-item label="故障标记字段">{{currentPreview.quality?.fault_flag_column||'无'}}</el-descriptions-item><el-descriptions-item label="参数列数">{{currentPreview.quality?.parameter_columns?.length??0}}</el-descriptions-item><el-descriptions-item label="采样点数">{{currentPreview.quality?.row_count??0}}</el-descriptions-item><el-descriptions-item label="正常 / 故障采样点">{{currentPreview.quality?.fault_label_summary?.counts?.['0']??0}} / {{currentPreview.quality?.fault_label_summary?.counts?.['1']??0}}</el-descriptions-item><el-descriptions-item label="首次故障时间戳">{{currentPreview.quality?.fault_label_summary?.first_fault_time??'无故障标签'}}</el-descriptions-item></el-descriptions><p>预览前 {{currentPreview.preview?.length||0}} 个采样点，诊断结果由参数计算；FaultFlag 用于核对真值。</p><el-table :data="currentPreview.preview||[]" height="360"><el-table-column v-for="column in currentPreview.columns||[]" :key="column" :prop="column" :label="`${column}${currentPreview.quality?.column_roles?.[column]==='timestamp'?'（时间戳）':currentPreview.quality?.column_roles?.[column]==='fault_label'?'（故障标签）':''}`" min-width="140"/></el-table></template></div></el-dialog>
    <el-dialog v-model="renameDialog" title="更改数据集名称" width="min(520px,94vw)"><p>当前名称：{{renameTarget?.name}}</p><el-input v-model="renameValue" maxlength="200" show-word-limit placeholder="请输入新的数据集名称" @keyup.enter="saveRename"/><template #footer><el-button @click="renameDialog=false">取消</el-button><el-button type="primary" :loading="renameSaving" @click="saveRename">保存名称</el-button></template></el-dialog>
    <el-dialog v-model="linkDialog" title="关联 PBS 单机产品" width="min(520px,94vw)"><p>数据集：{{linkTarget?.name}}</p><el-select v-model="linkNodeId" clearable filterable placeholder="请选择结构树中的单机产品" style="width:100%"><el-option v-for="node in products" :key="node.id" :label="`${node.pbs_code} · ${node.name}`" :value="node.id"/></el-select><template #footer><el-button @click="linkDialog=false">取消</el-button><el-button type="primary" :loading="linkSaving" @click="saveLink">保存关联</el-button></template></el-dialog>
  </div>
</template>
<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRouter } from 'vue-router'
import { isSimulinkDerived } from '../utils/datasetVisibility.js'
const rows=ref([]), products=ref([]), linkDialog=ref(false), linkTarget=ref(null), linkNodeId=ref(null), linkSaving=ref(false), renameDialog=ref(false), renameTarget=ref(null), renameValue=ref(''), renameSaving=ref(false), loading=ref(false), uploading=ref(false), isAdmin=ref(false), form=ref({source:'offline'}), filters=ref({q:'',source:'',fault_type:'',system:''})
const router=useRouter(),displayMode=ref('merged'),rebuilding=ref('')
const uploadMode=ref('single'),singleFile=ref(null),folderFiles=ref([]),folderName=ref(''),singleInput=ref(null),folderInput=ref(null),uploadError=ref('')
const cleaning=ref({enabled:true,hex_policy:'exclude_file',minimum_rows:3})
const cleaningDialog=ref(false),cleaningReport=ref({files:[],summary:{}}),cleaningDatasetId=ref(null),lastCleaningReports=ref([])
const cleaningSummaryText=computed(()=>{const s=cleaningReport.value.summary||{};return s.file_count==null?'全部文件均未满足导入条件，未发布数据集':`共 ${s.file_count} 个文件，接收 ${s.accepted_files} 个，排除 ${s.excluded_files} 个；${s.reordered_files} 个已排序，已过滤 ${s.removed_rows} 行。`})
async function openCleaning(row){try{const r=await fetch(`/api/v1/datasets/${row.id}/cleaning-report/`,{credentials:'include'});const j=await r.json();if(!r.ok)throw Error(j.detail||'清洗报告读取失败');cleaningReport.value=j;cleaningDatasetId.value=row.id;cleaningDialog.value=true}catch(e){ElMessage.error(e.message)}}
function showLastCleaning(){cleaningReport.value={files:lastCleaningReports.value};cleaningDatasetId.value=null;cleaningDialog.value=true}
function downloadOriginal(id,sourceId){window.open(`/api/v1/datasets/${id}/original/${sourceId?'?source_id='+encodeURIComponent(sourceId):''}`,'_blank')}
function downloadCleaningReport(){const blob=new Blob([JSON.stringify(cleaningReport.value,null,2)],{type:'application/json;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='上传清洗报告.json';a.click();URL.revokeObjectURL(url)}
const uploadPercent=ref(0),uploadStage=ref('uploading'),uploadSeconds=ref(0),uploadFileCount=ref(0)
let uploadTimer=null
onUnmounted(()=>clearInterval(uploadTimer))
watch(uploadMode,()=>{singleFile.value=null;folderFiles.value=[];folderName.value='';uploadError.value=''})
const visibleRows=computed(()=>rows.value.filter(dataset=>!isSimulinkDerived(dataset)&&(displayMode.value==='merged'?dataset.batch_role==='merged':!dataset.batch_role)))
const previewDialog=ref(false),previewLoading=ref(false),previewData=ref(null),sourcePreview=ref(null)
const currentPreview=computed(()=>sourcePreview.value||previewData.value)
async function previewDataset(row){previewDialog.value=true;previewLoading.value=true;previewData.value=null;sourcePreview.value=null;try{const response=await fetch(`/api/v1/datasets/${row.id}/`,{credentials:'include'});if(!response.ok)throw Error('数据预览加载失败');previewData.value=await response.json()}catch(e){ElMessage.error(e.message)}finally{previewLoading.value=false}}
async function previewSource(source){previewLoading.value=true;try{const r=await fetch(`/api/v1/datasets/${previewData.value.id}/source-detail/?source_id=${encodeURIComponent(source.source_id)}`,{credentials:'include'});const j=await r.json();if(!r.ok)throw Error(j.detail||'文件数值加载失败');sourcePreview.value=j}catch(e){ElMessage.error(e.message)}finally{previewLoading.value=false}}
function openSource(source,path){previewDialog.value=false;router.push({path,query:{dataset_id:previewData.value.id,source_id:source.source_id}})}
function downloadSource(source){window.open(`/api/v1/datasets/${previewData.value.id}/download/?source_id=${encodeURIComponent(source.source_id)}`,'_blank')}
const csrfHeaders=()=>{const token=document.cookie.split('; ').find(x=>x.startsWith('csrftoken='))?.slice(10);return token?{'X-CSRFToken':decodeURIComponent(token)}:{}}
async function load(){loading.value=true;try{const params=new URLSearchParams({_:`${Date.now()}`});Object.entries(filters.value).forEach(([k,v])=>{if(v)params.set(k,v)});const r=await fetch(`/api/v1/datasets/?${params}`,{credentials:'include',cache:'no-store'});if(!r.ok)throw Error('数据集加载失败');rows.value=await r.json()}finally{loading.value=false}}
function search(){load().catch(e=>ElMessage.error(e.message))}function resetFilters(){filters.value={q:'',source:'',fault_type:'',system:''};search()}
function selectFolder(event){
  folderFiles.value=[...event.target.files].filter(file=>/\.(csv|txt|data|json|jsonl|ndjson|xlsx)$/i.test(file.name))
  folderName.value=(folderFiles.value[0]?.webkitRelativePath||'').split('/')[0]
  uploadError.value=''
}
async function submitUpload(){
  if(uploading.value)return
  const folder=uploadMode.value==='folder'
  if(folder?!folderFiles.value.length:!singleFile.value)return
  uploading.value=true;uploadError.value='';lastCleaningReports.value=[]
  uploadPercent.value=0;uploadStage.value='uploading';uploadSeconds.value=0
  uploadFileCount.value=folder?folderFiles.value.length:1
  const started=Date.now()
  uploadTimer=setInterval(()=>{uploadSeconds.value=Math.floor((Date.now()-started)/1000)},1000)
  try{
    const body=new FormData()
    body.append('cleaning',JSON.stringify(cleaning.value))
    for(const key of ['name','fault_type','system','structure_node_id']){
      const value=form.value[key]
      if(value!==undefined&&value!==null&&String(value).trim())body.append(key,String(value).trim())
    }
    if(folder){
      body.append('folder_name',folderName.value)
      const metadata={}
      folderFiles.value.forEach((file,index)=>{body.append('files',file);metadata[index]={source_path:file.webkitRelativePath}})
      body.append('metadata',JSON.stringify(metadata))
    }else body.append('file',singleFile.value)
    const response=await axios.post(folder?'/api/v1/datasets/folder-import/':'/api/v1/datasets/',body,{
      withCredentials:true,headers:csrfHeaders(),
      onUploadProgress:event=>{
        if(event.total)uploadPercent.value=Math.min(100,Math.floor(event.loaded/event.total*100))
        if(event.total&&event.loaded>=event.total)uploadStage.value='processing'
      }
    })
    const dataset=response.data
    displayMode.value=folder?'merged':'independent'
    filters.value={q:'',source:'',fault_type:'',system:''}
    rows.value=[dataset,...rows.value.filter(row=>row.id!==dataset.id)]
    form.value={source:'offline'};singleFile.value=null;folderFiles.value=[];folderName.value=''
    if(singleInput.value)singleInput.value.value=''
    if(folderInput.value)folderInput.value.value=''
    const summary=dataset.batch_info?.import_summary
    if(summary){
      if(dataset.batch_info?.alignment==='not_aligned')ElMessage.warning(`文件已保存：接收 ${summary.accepted_files} 个，排除 ${summary.excluded_files} 个。暂不能整批对齐，请在“查看数据”中逐文件使用`)
      else ElMessage.success(`导入完成：接收 ${summary.accepted_files} 个文件，排除 ${summary.excluded_files} 个。详见清洗报告`)
      await openCleaning(dataset)
    }
    else ElMessage.success(`“${dataset.name}”已加入下方${folder?'整批数据':'独立文件'}列表，可直接检测和回放`)
    await load().catch(()=>ElMessage.warning('数据已导入；列表刷新失败，请点击检索重新加载'))
  }catch(error){uploadError.value=error.response?.data?.detail||error.message||'导入失败，请检查文件内容';lastCleaningReports.value=error.response?.data?.cleaning_reports||[]}
  finally{clearInterval(uploadTimer);uploadTimer=null;uploading.value=false}
}
async function rebuild(row){rebuilding.value=row.batch_key;try{const r=await fetch(`/api/v1/datasets/${row.id}/rebuild-batch/`,{method:'POST',credentials:'include',headers:csrfHeaders()});const j=await r.json();if(!r.ok)throw Error(j.detail||'批次合并失败');await load();ElMessage.success('批次已重新合并')}catch(e){ElMessage.error(e.message)}finally{rebuilding.value=''}}
function download(row){window.open(`/api/v1/datasets/${row.id}/download/`,'_blank')}
function openRename(row){renameTarget.value=row;renameValue.value=row.name||'';renameDialog.value=true}
async function saveRename(){if(!renameTarget.value||renameSaving.value)return;const name=renameValue.value.trim();if(!name)return ElMessage.warning('请输入数据集名称');renameSaving.value=true;try{const r=await fetch(`/api/v1/datasets/${renameTarget.value.id}/`,{method:'PATCH',credentials:'include',headers:{'Content-Type':'application/json',...csrfHeaders()},body:JSON.stringify({name})});const j=await r.json();if(!r.ok)throw Error(j.detail||'名称修改失败');renameDialog.value=false;await load();ElMessage.success('数据集名称已更新')}catch(e){ElMessage.error(e.message)}finally{renameSaving.value=false}}
function openLink(row){linkTarget.value=row;linkNodeId.value=row.structure_node_id;linkDialog.value=true}
async function saveLink(){if(!linkTarget.value)return;linkSaving.value=true;try{const r=await fetch(`/api/v1/datasets/${linkTarget.value.id}/`,{method:'PATCH',credentials:'include',headers:{'Content-Type':'application/json',...csrfHeaders()},body:JSON.stringify({structure_node_id:linkNodeId.value})});const j=await r.json();if(!r.ok)throw Error(j.detail||'关联失败');linkDialog.value=false;await load();ElMessage.success('PBS 关联已保存')}catch(e){ElMessage.error(e.message)}finally{linkSaving.value=false}}
async function remove(row){try{await ElMessageBox.confirm(`将永久删除"${row.name}"及其 CSV 文件。`,'删除数据集',{type:'warning'});const r=await fetch(`/api/v1/datasets/${row.id}/`,{method:'DELETE',credentials:'include',headers:csrfHeaders(),cache:'no-store'});if(!r.ok)throw Error('删除失败');await load();ElMessage.success('数据集已删除')}catch(e){if(e!=='cancel'&&e!=='close')ElMessage.error(e.message||'删除失败')}}
onMounted(async()=>{try{const [profile,structure]=await Promise.all([fetch('/api/v1/permissions/profile/',{credentials:'include'}),fetch('/api/v1/phm/acceptance/structure/',{credentials:'include'})]);if(profile.ok)isAdmin.value=(await profile.json()).role==='admin';if(structure.ok)products.value=((await structure.json()).results||[]).filter(node=>node.node_type==='product');await load()}catch(e){ElMessage.error(e.message)}})
</script>
<style scoped>.page{max-width:1400px}.dataset-tabs{margin:8px 0 18px}.el-form{padding:14px;background:#f7f9fc;margin-bottom:18px}.el-form-item{margin-bottom:12px}.el-form-item .el-select{width:260px}.filters{margin-bottom:16px}.filters .el-form{background:transparent;padding:0;margin:0}.dataset-help{margin:4px 0 0;color:#718198;font-size:13px}.filter-head{display:flex;gap:16px;align-items:center}.filter-head span{color:#718198;font-size:13px}.selection-toolbar{display:flex;gap:12px;align-items:center;margin:12px 0;color:#60728a}.selection-toolbar span{margin-right:auto}</style>

<style scoped>
.upload-panel{padding:20px;background:#f7f9fc;border:1px solid #e1e8f0;border-radius:8px;margin-bottom:24px}.upload-tabs{margin-bottom:20px}.upload-panel .el-form{padding:0;margin-bottom:8px;background:transparent}.upload-panel .dataset-help{font-size:14px;line-height:1.8}.upload-panel .el-alert{margin-top:12px}.upload-panel input[type=file]{max-width:100%}
.upload-progress{max-width:760px;margin-top:14px}.upload-progress p{color:#526a86;font-size:14px;line-height:1.6;margin:6px 0}
.cleaning-settings{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0}.cleaning-settings .el-select{width:310px}.cleaning-settings .el-select:last-child{width:220px}
</style>
