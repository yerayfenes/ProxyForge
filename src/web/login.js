"use strict";
const form=document.getElementById("login");
form.onsubmit=async e=>{
  e.preventDefault();
  const button=document.getElementById("submit"),status=document.getElementById("login-status");
  button.disabled=true;status.textContent="Iniciando sesión…";
  try{
    const response=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({username:document.getElementById("username").value,password:document.getElementById("password").value})});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error||"No se pudo iniciar sesión.");
    window.location.replace("/");
  }catch(error){status.textContent=error.message;button.disabled=false;}
};
