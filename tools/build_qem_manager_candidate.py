"""Derive an independent inspection-compatible manager from the verified local export."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path


BASE_SHA256 = '2c091c1eaf56540b82aa869cd3f0f4e9f539e3cd9716f93bd354b28710d0c487'
BASE_ID = '01d40992-8e92-49ab-aa40-2a0f12e94fe2'
CANDIDATE_ID = 'b71c8791-ec55-4750-9ca3-5965b3e1ae52'
VARIABLE = 'ManagerPythonInspectionReceipt'

CAPTURE = '''using System;
using Quicker.Public;
public static class QemCapturePythonInspection
{
    public static void Exec(IStepContext context)
    {
        if (!String.Equals(Convert.ToString(context.GetVarValue("ManagerApiOperation")), "inspect", StringComparison.OrdinalIgnoreCase)
            || !String.Equals(Convert.ToString(context.GetVarValue("ManagerDynamicEnvId")), "python", StringComparison.OrdinalIgnoreCase)) return;
        var ok = context.GetVarValue("ManagerDynamicCheckSuccess");
        string receipt = ok is bool && (bool)ok ? Convert.ToString(context.GetVarValue("ManagerDynamicCheckResult")) : "";
        context.SetVarValue("ManagerPythonInspectionReceipt", receipt ?? "");
    }
}'''

RUNTIME = r'''    static string PythonRuntime(string receipt)
    {
        if (String.IsNullOrWhiteSpace(receipt) || receipt.Length > 131072) return "";
        try
        {
            var response = JObject.Parse(receipt);
            if ((string)response["protocol"] != "qem.environment.v1" || (string)response["operation"] != "inspect"
                || response["targets"] is not JArray entries) return "";
            JObject runtime = null;
            bool found = false;
            foreach (var entry in entries)
            {
                if (entry is not JObject e || (string)e["id"] != "python") continue;
                if (found) return "";
                found = true;
                runtime = e["runtime"] as JObject;
            }
            if (runtime == null || runtime["ready"]?.Type != JTokenType.Boolean || !(bool)runtime["ready"]
                || runtime["managedExecutable"]?.Type != JTokenType.String) return "";
            string path = (string)runtime["managedExecutable"];
            if (path.Length < 4 || !Char.IsLetter(path[0]) || path[1] != ':' || (path[2] != '\\' && path[2] != '/')
                || !path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) return "";
            var hint = new JObject { ["ready"] = true, ["managedExecutable"] = path };
            if (runtime["version"]?.Type == JTokenType.String) hint["version"] = (string)runtime["version"];
            return ",\"runtime\":" + hint.ToString(Newtonsoft.Json.Formatting.None);
        }
        catch (Newtonsoft.Json.JsonException) { return ""; }
        catch (InvalidCastException) { return ""; }
    }
'''


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('Unexpected manager script structure')
    return text.replace(old, new, 1)


def build(original):
    if hashlib.sha256(original).hexdigest() != BASE_SHA256:
        raise ValueError('Manager export SHA-256 does not match the reviewed source')
    draft = json.loads(original.decode('utf-8-sig'))
    if draft['Id'] != BASE_ID or draft['OperationType'] != 'xAction' or draft['UseSource']:
        raise ValueError('Unexpected manager identity')
    draft['Id'] = CANDIDATE_ID
    draft['Presentation']['Title'] = '运行环境管理（Python 联动验收）'
    program = draft['OperationPayload']
    variables = program['Variables']
    variables.append(variables[0] | {'Key': VARIABLE, 'Desc': '本次外部 Python 检查的结果'})

    steps = program['Steps']
    check_loop = steps[18]['IfSteps'][0]['IfSteps']
    if check_loop[-1]['OutputParams'].get('var:CheckResult') != 'ManagerDynamicCheckResult':
        raise ValueError('Manager inspection output binding changed')
    aggregate = steps[19]['IfSteps'][0]['InputParams']['script']
    capture = deepcopy(steps[19]['IfSteps'][0])
    capture['InputParams']['script']['Value'] = CAPTURE
    capture['Note'] = '保留本次 Python 检查结果供外部调用方读取。'
    check_loop.append(capture)

    script = replace_once(aggregate['Value'], 'using Quicker.Public;', 'using Quicker.Public;\nusing Newtonsoft.Json.Linq;')
    script = replace_once(script, '    public static void Exec', RUNTIME + '    public static void Exec')
    field = r'+(ready?"true":"false")+"}");'
    hint = '''            string runtime = itemOk && op == "inspect" && id == "python"
                ? PythonRuntime(G(c, "ManagerPythonInspectionReceipt")) : "";
'''
    script = replace_once(script, '            targets.Add(', hint + '            targets.Add(')
    aggregate['Value'] = replace_once(script, field, r'+(ready?"true":"false")+runtime+"}");')
    return draft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manager-export', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.output.name.endswith('.v2.json'):
        parser.error('--output must end in .v2.json')
    draft = build(args.manager_export.read_bytes())
    with args.output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(draft, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({'candidate_id': CANDIDATE_ID, 'sha256': hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    main()
