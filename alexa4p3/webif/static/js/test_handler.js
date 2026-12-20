var selectedDevice;

//*******************************************
// Button Handler for saving Commandlet
//*******************************************

function BtnSave(result)
{
    document.getElementById("txtresult").value = "";


    if (document.getElementById("txtCmdName").value == "")
	{
        alert (document.getElementById("myForm").dataset.missingName);
	  return;
	}
/*
    if (document.getElementById("txtApiUrl").value == "")
	{
 	  alert ("No API-URL given for CommandLet, please enter one");
	  return;
	}
*/
    document.getElementById("txtButton").value ="BtnSave";

    myPayload = myCodeMirrorConf.getValue();
    StoreCMD
	(
         document.getElementById("txtValue").value,
         document.getElementById("selectedDevice").value,
         myPayload,
         document.getElementById("txtCmdName").value,
         document.getElementById("txtApiUrl").value,
         document.getElementById("txtDescription").value
	);

}

//*******************************************
// Button Handler for checking Json
//*******************************************

function BtnCheck(result)
{

    document.getElementById("txtButton").value ="BtnCheck";
    try {
	// Block of code to try
	myValue = document.getElementById("txtValue").value
	myPayload = myCodeMirrorConf.getValue();
	myPayload = myPayload.replace("<mValue>",myValue);
	var myTest = JSON.stringify(JSON.parse(myPayload),null,2)
	myCodeMirrorConf.setValue(myTest);
	myCodeMirrorConf.focus;
	myCodeMirrorConf.setCursor(myCodeMirrorConf.lineCount(),0);
	document.getElementById("txtresult").value = document.getElementById("myForm").dataset.jsonValid;
	document.getElementById("resultOK").style.visibility="visible";
	document.getElementById("resultNOK").style.visibility="hidden";
	
        }
    catch(err) {
         // Block of code to handle errors
	document.getElementById("txtresult").value = document.getElementById("myForm").dataset.jsonInvalid+"\n"+err;
	document.getElementById("resultOK").style.visibility="hidden";
	document.getElementById("resultNOK").style.visibility="visible";
	} 
}

//*******************************************
// Button Handler for testing
//*******************************************

function BtnTest(result)
{
   selectedDevice = document.getElementById("selectedDevice").value;

    if (selectedDevice == "no Device selected")
	{
        alert(document.getElementById("selectedDevice").dataset.noSelection);
	  return;
	}
    txtValue = document.getElementById("txtValue").value;
    if (txtValue == "" && myCodeMirrorConf.getValue().search("nValue") > 0)
	{
        alert (document.getElementById("myForm").dataset.missingValue);
	  return;
	}

    document.getElementById("txtButton").value ="BtnTest";
    myPayload = myCodeMirrorConf.getValue();

    TestCMD
	(
         document.getElementById("txtValue").value,
         document.getElementById("selectedDevice").value,
         myPayload,
         document.getElementById("txtCmdName").value,
         document.getElementById("txtApiUrl").value,
         document.getElementById("txtDescription").value
	);
}

//*******************************************
// Button Handler for deleting
//*******************************************

function BtnDelete(result)
{
   buildCmdSequence();
   return
    var filetodelete = document.getElementById("txtCmdName").value;
    if (filetodelete == "") {
         alert ("No Command selected to delete, first select one");
         return;
        }
    filetodelete=filetodelete+".cmd";
    var r = confirm("Your really want to delete\n\n"+ filetodelete + "\n\nContinue ?");
    if (r == false) {
        return;
        } 
    document.getElementById("txtButton").value ="BtnDelete";
    DeleteCMD
	(
         document.getElementById("txtValue").value,
         document.getElementById("selectedDevice").value,
         "",
         document.getElementById("txtCmdName").value,
         document.getElementById("txtApiUrl").value,
         document.getElementById("txtDescription").value
	);
}


//*************************************************************
// ValidateLoginResponse -checks the login-button
//*************************************************************

function ValidateLoginResponse(response)
{
var myResult = ""
var temp = ""
var objResponse = JSON.parse(response)
for (x in objResponse)
    {
     temp = temp + objResponse[x]+"\n";
    }

document.getElementById("txt_Result").innerHTML = temp;
}

//*************************************************************
// ValidateEncodeResponse -checks the login-button
//*************************************************************

function ValidateEncodeResponse(response)
{
var myResult = ""
var temp = ""
var objResponse = JSON.parse(response)
for (x in objResponse)
    {
     if (x == "0")
 	{
	  document.getElementById("txtEncoded").value = objResponse[x].substr(8);	  
	}
     else
	{
	  temp = temp + objResponse[x]+"\n";
	}
    }

document.getElementById("txt_Result").value = temp;
}



//*************************************************************
// ValidateResponse - checks the response for button-Actions
//*************************************************************

function ValidateResponse(response)
{
var myResult = ""
var temp = ""
var objResponse = JSON.parse(response)
for (x in objResponse[0])
    {
      if (x == "Status") {
	  myResult = objResponse[0][x];
	}
      else {
          temp = temp + objResponse[0][x]+"\n";
        }
    }

document.getElementById("txtresult").value = temp;
if (myResult == "OK")
{
 document.getElementById("resultOK").style.visibility="visible";
 document.getElementById("resultNOK").style.visibility="hidden";
 reloadCmds();
}
else
{
 document.getElementById("resultOK").style.visibility="hidden";
 document.getElementById("resultNOK").style.visibility="visible";
}

}

//*******************************************
// Function to Test Command-Let
//*******************************************

function TestCMD(txtValue,selectedDevice,txt_payload,txtCmdName,txtApiUrl,txtDescription) {
	$.ajax({
		url: "handle_buttons.html",
		type: "GET",
		data: { txtValue : txtValue,
			selectedDevice:selectedDevice,
			txtButton : "BtnTest",
			txt_payload : txt_payload,
			txtCmdName : txtCmdName,
			txtApiUrl : txtApiUrl,
			txtDescription : txtDescription} ,
		contentType: "application/json; charset=utf-8",
		success: function (response) {
				ValidateResponse(response)
		},
		error: function () {
			document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
			document.getElementById("resultOK").style.visibility="hidden";
			document.getElementById("resultNOK").style.visibility="visible";
		}
	});
  return
}

//*******************************************
// Function to Save Command-Let
//*******************************************

function StoreCMD(txtValue,selectedDevice,txt_payload,txtCmdName,txtApiUrl,txtDescription) {
	$.ajax({
		url: "handle_buttons.html",
		type: "GET",
		data: { txtValue : "",
			selectedDevice:selectedDevice,
			txtButton : "BtnSave",
			txt_payload : txt_payload,
			txtCmdName : txtCmdName,
			txtApiUrl : txtApiUrl,
			txtDescription : txtDescription} ,
		contentType: "application/json; charset=utf-8",
		success: function (response) {
				ValidateResponse(response)
		},
		error: function () {
			document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
			document.getElementById("resultOK").style.visibility="hidden";
			document.getElementById("resultNOK").style.visibility="visible";
		}
	});
  return
}

//*******************************************
// Function to Delete Command-Let
//*******************************************

function DeleteCMD(txtValue,selectedDevice,txt_payload,txtCmdName,txtApiUrl,txtDescription) {
	$.ajax({
		url: "handle_buttons.html",
		type: "GET",
		data: { txtValue : "",
			selectedDevice:selectedDevice,
			txtButton : "BtnDelete",
			txt_payload : txt_payload,
			txtCmdName : txtCmdName,
			txtApiUrl : txtApiUrl,
			txtDescription : txtDescription} ,
		contentType: "application/json; charset=utf-8",
		success: function (response) {
				ValidateResponse(response)
		},
		error: function () {
			document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
			document.getElementById("resultOK").style.visibility="hidden";
			document.getElementById("resultNOK").style.visibility="visible";
		}
	});
  return
}


//************************************************
// OnClick-function for Command-List
//************************************************

function SelectCmd()
{

//$("#AlexaDevices").on("click", "tr",function()
  
   var value = $(this).closest("tr").find("td").first().text();

   if (value != "") {
	alert(value);
      }
  
}

//************************************************
// builds and show table with saves Commandlets
//************************************************


function build_cmd_list(result)
{

    var temp ="";
    temp = "<div class='table-responsive' id='tableCommands' href='#' onclick='SelectCmd()'  style=min-width: 30px;><table class='table table-striped table-hover'>";
    temp = temp + "<thead><tr class='shng_heading'><th class='py-1'></th></tr></thead>";
    temp = temp + "<tbody>";
	
    $.each(result, function(index, element) {
        temp = temp + "<a href='SelectListItem'><tr><td class='py-1'>"+ element.Name + "</td></tr>";
    	        
    })
    temp = temp + "</tbody></table></div>";
    $('#Cmds').html(temp);
    $('#tableCommands thead th').text(document.getElementById("Cmds").dataset.commandName);

    $('#tableCommands').on("click", "tr",function()
     {
       var value = $(this).closest("tr").find("td").first().text();
       if (value != "") {
       LoadCommand(value);
     }
    });



}


//*******************************************
// reloads the list with the Command-Lets
//*******************************************

function reloadCmds()
{
        $("#refresh-element").addClass("fa-spin");
        $("#reload-element").addClass("fa-spin");
        $("#cardOverlay").show();
        $.getJSON("build_cmd_list_html", function(result)
        		{
	        	build_cmd_list(result);
	            window.setTimeout(function()
	            		{
		                $("#refresh-element").removeClass("fa-spin");
		                $("#reload-element").removeClass("fa-spin");
		                $("#cardOverlay").hide();
	            		}, 300);

        		});
    
}

//*******************************************
// Load Commandlet to Web-Site
//*******************************************
var lastCommandRequest = 0;

function LoadCommand(txtCmdName)
{
	var requestId = ++lastCommandRequest;
	$.ajax({
		url: "handle_buttons.html",
		type: "GET",
		data: { txtValue : "",
			selectedDevice:"",
			txtButton : "BtnLoad",
			txt_payload : "",
			txtCmdName : txtCmdName,
			txtApiUrl : "",
			txtDescription : ""} ,
		contentType: "application/json; charset=utf-8",
		success: function (response) {
			if (requestId === lastCommandRequest) {
				ShowCommand(response,txtCmdName);
			}
		},
		error: function () {
			if (requestId !== lastCommandRequest) {
				return;
			}
			document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
			document.getElementById("resultOK").style.visibility="hidden";
			document.getElementById("resultNOK").style.visibility="visible";
		}
	});
  return
}

//*******************************************
// Load 2 Fields
//*******************************************
function ShowCommand(response,txtCmdName)
{
	var command;
	try {
		command = JSON.parse(response)[0];
	}
	catch (error) {
		document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
		document.getElementById("resultOK").style.visibility="hidden";
		document.getElementById("resultNOK").style.visibility="visible";
		return;
	}
	if (!command || command.Status !== "OK") {
		document.getElementById("txtresult").value = (command && command.value1) ||
			document.getElementById("myForm").dataset.communicationError;
		document.getElementById("resultOK").style.visibility="hidden";
		document.getElementById("resultNOK").style.visibility="visible";
		return;
	}
	var payload;
	try {
		payload = typeof command.payload === "string" ? JSON.parse(command.payload) : command.payload;
	}
	catch (error) {
		document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
		document.getElementById("resultOK").style.visibility="hidden";
		document.getElementById("resultNOK").style.visibility="visible";
		return;
	}
	if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
		document.getElementById("txtresult").value = document.getElementById("myForm").dataset.communicationError;
		document.getElementById("resultOK").style.visibility="hidden";
		document.getElementById("resultNOK").style.visibility="visible";
		return;
	}
	document.getElementById("txtCmdName").value = txtCmdName;
	document.getElementById("txtDescription").value = command.Description;
	document.getElementById("txtApiUrl").value = command.myUrl;
	myCodeMirrorConf.setValue(JSON.stringify(payload, null, 2));
	myCodeMirrorConf.setCursor(myCodeMirrorConf.lineCount(), 0);
	document.getElementById("txtresult").value = command.Status;
	document.getElementById("resultOK").style.visibility="visible";
	document.getElementById("resultNOK").style.visibility="hidden";
}


