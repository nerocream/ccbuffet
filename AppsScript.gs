// ccbuffet 可选 Google 接口。请在项目的脚本属性设置 API_TOKEN，不要把密钥写进脚本。
function doPost(e) {
  let calls = 0, characters = 0;
  const send = obj => ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
  try {
    const p = JSON.parse(e.postData.contents);
    const token = PropertiesService.getScriptProperties().getProperty("API_TOKEN");
    if (!token || token !== p.token) return send({success:false,error:"auth"});
    const source = p.source || "";
    const target = p.target || "zh-CN";
    if (!["","en","ja"].includes(source) || !["zh-CN","zh-TW"].includes(target)
        || !Array.isArray(p.texts) || p.texts.length < 1 || p.texts.length > 30
        || p.texts.some(t => typeof t !== "string" || !t.trim() || t.length > 2000))
      return send({success:false,error:"input"});
    const translations = p.texts.map(s => {
      calls++;
      characters += Array.from(s).length;
      return LanguageApp.translate(s, source, target);
    });
    return send({success:true,translations,calls,characters});
  } catch (ex) {
    return send({success:false,error:"translate",calls,characters});
  }
}
