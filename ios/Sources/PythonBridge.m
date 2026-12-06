#import "PythonBridge.h"
#import <Python/Python.h>

static BOOL gPythonInitialized = NO;

@implementation PythonBridge

+ (BOOL)startBackendWithWebappDir:(NSString *)webappDir
                          dataDir:(NSString *)dataDir
                          dictSrc:(NSString *)dictSrc
                            error:(NSError * _Nullable * _Nullable)error {
    NSBundle *bundle = [NSBundle mainBundle];
    NSString *resourcePath = bundle.resourcePath;
    if (!resourcePath) {
        if (error) {
            *error = [NSError errorWithDomain:@"OpenRailFanAI" code:1
                                     userInfo:@{NSLocalizedDescriptionKey: @"无法定位应用资源目录"}];
        }
        return NO;
    }

    NSString *stdlib = [resourcePath stringByAppendingPathComponent:@"python-stdlib"];
    NSString *dynload = [stdlib stringByAppendingPathComponent:@"lib-dynload"];
    NSString *packages = [resourcePath stringByAppendingPathComponent:@"app_packages"];
    NSString *backend = [resourcePath stringByAppendingPathComponent:@"backend"];
    NSString *certFile = [packages stringByAppendingPathComponent:@"certifi/cacert.pem"];

    if (!gPythonInitialized) {
        PyStatus status;
        PyConfig config;
        PyConfig_InitIsolatedConfig(&config);
        config.write_bytecode = 0;
        config.parse_argv = 0;
        config.install_signal_handlers = 0;

        status = PyConfig_SetBytesString(&config, &config.home, resourcePath.UTF8String);
        if (PyStatus_Exception(status)) {
            PyConfig_Clear(&config);
            if (error) {
                *error = [NSError errorWithDomain:@"OpenRailFanAI" code:2
                                         userInfo:@{NSLocalizedDescriptionKey: @"Python home 初始化失败"}];
            }
            return NO;
        }

        config.module_search_paths_set = 1;
        NSArray<NSString *> *paths = @[stdlib, dynload, packages, backend];
        for (NSString *p in paths) {
            wchar_t *wp = Py_DecodeLocale(p.UTF8String, NULL);
            if (wp) {
                PyWideStringList_Append(&config.module_search_paths, wp);
                PyMem_RawFree(wp);
            }
        }

        status = Py_InitializeFromConfig(&config);
        PyConfig_Clear(&config);
        if (PyStatus_Exception(status)) {
            if (error) {
                NSString *msg = status.err_msg ? [NSString stringWithUTF8String:status.err_msg] : @"Python 运行时启动失败";
                *error = [NSError errorWithDomain:@"OpenRailFanAI" code:3
                                         userInfo:@{NSLocalizedDescriptionKey: msg}];
            }
            return NO;
        }
        // Release GIL so background Python threads can run freely.
        PyEval_SaveThread();
        gPythonInitialized = YES;
    }

    PyGILState_STATE gil = PyGILState_Ensure();
    BOOL ok = NO;
    PyObject *mod = PyImport_ImportModule("ios_server");
    if (mod) {
        PyObject *fn = PyObject_GetAttrString(mod, "start");
        if (fn && PyCallable_Check(fn)) {
            PyObject *args = Py_BuildValue("(ssss)",
                                           webappDir.UTF8String,
                                           dataDir.UTF8String,
                                           dictSrc.UTF8String,
                                           certFile.UTF8String);
            PyObject *res = PyObject_CallObject(fn, args);
            Py_XDECREF(args);
            if (res) {
                ok = YES;
                Py_DECREF(res);
            }
        }
        Py_XDECREF(fn);
        Py_DECREF(mod);
    }
    if (!ok) {
        PyErr_Print();
        if (error) {
            *error = [NSError errorWithDomain:@"OpenRailFanAI" code:4
                                     userInfo:@{NSLocalizedDescriptionKey: @"无法启动内置 Python 服务"}];
        }
    }
    PyGILState_Release(gil);
    return ok;
}

+ (NSString *)pollStatusJSON {
    if (!gPythonInitialized) {
        return @"{\"port\":0,\"ready\":false,\"error\":\"\"}";
    }
    PyGILState_STATE gil = PyGILState_Ensure();
    NSString *result = @"{\"port\":0,\"ready\":false,\"error\":\"\"}";
    PyObject *mod = PyImport_ImportModule("ios_server");
    if (mod) {
        PyObject *fn = PyObject_GetAttrString(mod, "status_json");
        if (fn && PyCallable_Check(fn)) {
            PyObject *res = PyObject_CallNoArgs(fn);
            if (res && PyUnicode_Check(res)) {
                const char *utf8 = PyUnicode_AsUTF8(res);
                if (utf8) {
                    result = [NSString stringWithUTF8String:utf8];
                }
            }
            Py_XDECREF(res);
        }
        Py_XDECREF(fn);
        Py_DECREF(mod);
    }
    PyGILState_Release(gil);
    return result;
}

@end
