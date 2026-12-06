#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface PythonBridge : NSObject

+ (BOOL)startBackendWithWebappDir:(NSString *)webappDir
                          dataDir:(NSString *)dataDir
                          dictSrc:(NSString *)dictSrc
                            error:(NSError * _Nullable * _Nullable)error;

/// Returns JSON string: {"port":int,"ready":bool,"error":string}
+ (NSString *)pollStatusJSON;

@end

NS_ASSUME_NONNULL_END
