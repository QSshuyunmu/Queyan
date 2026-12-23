using System;
using System.IO;
using System.Drawing;
using System.Diagnostics;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class Queyan : Form {
    readonly WebView2 view = new WebView2();
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    const string page = "https://queyan.invalid/live.html";
    Process child;
    bool closing;
    readonly SemaphoreSlim send = new SemaphoreSlim(1);
    FormWindowState prior;
    public Queyan() {
        Text = "雀研 · Queyan";
        Icon = new Icon(Path.Combine(root,"jade.ico"));
        Size = new Size(1350,860);
        MinimumSize = new Size(850,570);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(12,26,30);
        view.DefaultBackgroundColor = BackColor;
        view.Dock = DockStyle.Fill;
        Controls.Add(view);
    }
    void Fail(string msg) {
        if(closing)return;
        closing=true;
        MessageBox.Show(this,msg,Text,MessageBoxButtons.OK,MessageBoxIcon.Error);
        Close();
    }
    protected override async void OnShown(EventArgs e) {
        base.OnShown(e);
        try {
            string profile=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Queyan","Desktop");
            var info = new ProcessStartInfo(Path.Combine(root,@"python\python.exe"),"-B -u desktop_worker.py") {
                WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,
                RedirectStandardInput=true,RedirectStandardOutput=true,
                StandardOutputEncoding=System.Text.Encoding.UTF8
            };
            info.EnvironmentVariables["OPENBLAS_NUM_THREADS"]="1";
            info.EnvironmentVariables.Remove("DOJO_PORT");
            info.EnvironmentVariables.Remove("DOJO_MIKIRI");
#if TEST
            profile=Path.Combine(root,"qa");
            info.EnvironmentVariables["DOJO_SAVE"]=Path.Combine(profile,"records");
#endif
            child=Process.Start(info);
            child.OutputDataReceived+=(s,a)=>{
                if(closing || !IsHandleCreated)return;
                BeginInvoke(new Action(()=>{
                    if(closing)return;
                    if(a.Data==null)Fail("Game engine stopped. Check desktop.log.");
                    else if(view.CoreWebView2!=null)view.CoreWebView2.PostWebMessageAsJson(a.Data);
                }));
            };
            child.BeginOutputReadLine();
            var env=await CoreWebView2Environment.CreateAsync(null,profile);
            if(closing)return;
            await view.EnsureCoreWebView2Async(env);
            var web=view.CoreWebView2;
            web.SetVirtualHostNameToFolderMapping("queyan.invalid",Path.Combine(root,"ui"),CoreWebView2HostResourceAccessKind.Deny);
            web.Settings.AreDefaultContextMenusEnabled=false;
            web.Settings.AreDevToolsEnabled=false;
            web.Settings.IsStatusBarEnabled=false;
            web.NewWindowRequested+=(s,a)=>a.Handled=true;
            web.NavigationStarting+=(s,a)=>{if(a.Uri.Split('#')[0]!=page)a.Cancel=true;};
            web.ContainsFullScreenElementChanged+=(s,a)=>{
                if(web.ContainsFullScreenElement){
                    prior=WindowState;
                    WindowState=FormWindowState.Normal;FormBorderStyle=FormBorderStyle.None;WindowState=FormWindowState.Maximized;
                }else{FormBorderStyle=FormBorderStyle.Sizable;WindowState=prior;}
            };
            web.WebMessageReceived+=async(s,a)=>{
                if(closing||a.Source.Split('#')[0]!=page)return;
                var json=a.WebMessageAsJson;
#if TEST
                if(json.StartsWith("\"")){File.AppendAllText(Path.Combine(root,"test.log"),json+Environment.NewLine);return;}
#endif
                await send.WaitAsync();
                try {
                    if(!closing){
                        var bytes=System.Text.Encoding.UTF8.GetBytes(json.Replace("\n"," ")+"\n");
                        await child.StandardInput.BaseStream.WriteAsync(bytes,0,bytes.Length);
                        await child.StandardInput.BaseStream.FlushAsync();
                    }
                }catch(Exception x){Fail(x.Message);}finally{send.Release();}
            };
#if TEST
            await web.AddScriptToExecuteOnDocumentCreatedAsync(File.ReadAllText(Path.Combine(root,"test.js")));
#endif
            web.Navigate(page);
        }catch(Exception x){Fail(x.Message);}
    }
    protected override void OnFormClosing(FormClosingEventArgs e){
        closing=true;
        if(child!=null){
            try{child.StandardInput.Close();child.WaitForExit(2000);}catch(InvalidOperationException){}
            child.Dispose();
        }
        view.Dispose();base.OnFormClosing(e);
    }
    [STAThread] static void Main(){
        bool first;
        using(var guard=new Mutex(true,@"Local\Queyan.Desktop.V1",out first)){
            if(!first)return;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Queyan());
        }
    }
}
